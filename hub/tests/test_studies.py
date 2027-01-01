"""The studies registry: members' API, the coordinator's API, and the site list it reads.

Run from hub/: python -m unittest tests.test_studies
STUDIES_TEST_DATABASE_URL runs it on Postgres; SQLite otherwise.
"""

import base64
import copy
import hashlib
import json
import logging
import os
import socket
import socketserver
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from email import message_from_bytes, policy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import jwt
import requests
import uvicorn
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from cryptography.x509.oid import NameOID
from fastapi.testclient import TestClient
from sqlalchemy import MetaData, Table, create_engine, insert, text

from sitelist.sitelist import build as build_site_list
from sitelist.sitelist import publish as publish_site_list
from studies import db, documents, mail, registry
from studies.__main__ import MIGRATIONS, answers_over_tls, migrate, mutual_tls
from studies.app import API, INTERNAL, internal_app, members_app
from studies.config import Settings
from studies.sites import NoSiteList, SiteList
from tests import test_mirror

EDITOR = "biochef-editor"
EDITOR_ORIGIN = "https://biochef.example.org"
CHARSET = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"


def certificate(folder, name):
    """A certificate that signs itself, as `name`.pem and `name`.key."""
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = datetime.now(timezone.utc)
    made = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=5)).not_valid_after(now + timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .sign(key, hashes.SHA256()))
    (folder / f"{name}.pem").write_bytes(made.public_bytes(serialization.Encoding.PEM))
    (folder / f"{name}.key").write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption()))


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _polymod(values):
    generator = [0x3B6A57B2, 0x26508E6D, 0x1EA119FA, 0x3D4233DD, 0x2A1462B3]
    check = 1
    for value in values:
        top = check >> 25
        check = (check & 0x1FFFFFF) << 5 ^ value
        for i in range(5):
            check ^= generator[i] if (top >> i) & 1 else 0
    return check


def age_recipient(key: X25519PrivateKey) -> str:
    """The key's age recipient: bech32, as age writes it."""
    raw = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    acc, bits, data = 0, 0, []
    for byte in raw:
        acc = (acc << 8) | byte
        bits += 8
        while bits >= 5:
            bits -= 5
            data.append((acc >> bits) & 31)
    if bits:
        data.append((acc << (5 - bits)) & 31)
    hrp = "age"
    expanded = [ord(c) >> 5 for c in hrp] + [0] + [ord(c) & 31 for c in hrp]
    polymod = _polymod(expanded + data + [0] * 6) ^ 1
    checksum = [(polymod >> 5 * (5 - i)) & 31 for i in range(6)]
    return hrp + "1" + "".join(CHARSET[d] for d in data + checksum)


class Issuer:
    """LS Login, as far as the registry sees it: discovery, keys, and tokens it signs."""

    def __init__(self, name="login"):
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(self.key.public_key()))
        jwk.update(kid="rsa1", use="sig", alg="RS256")
        issuer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path.endswith("/.well-known/openid-configuration"):
                    body = {"issuer": issuer.url, "jwks_uri": issuer.url + "jwks"}
                elif self.path.endswith("/jwks"):
                    body = {"keys": [jwk]}
                else:
                    self.send_error(404)
                    return
                data = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/{name}/"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def token(self, sub, nonce, *, audience=EDITOR, lifetime=300, key=None, **claims):
        moment = int(time.time())
        body = {"iss": self.url, "sub": sub, "aud": audience, "iat": moment,
                "exp": moment + lifetime, "nonce": nonce, **claims}
        return jwt.encode(body, key or self.key, algorithm="RS256", headers={"kid": "rsa1"})


class Person:
    """Someone with an LS Login account and the two keys the editor makes for them."""

    def __init__(self, issuer: Issuer, sub: str):
        self.issuer, self.sub = issuer, sub
        self.signing = ec.generate_private_key(ec.SECP256R1())
        numbers = self.signing.public_key().public_numbers()
        self.jwk = {"crv": "P-256", "kty": "EC", "x": b64url(numbers.x.to_bytes(32, "big")),
                    "y": b64url(numbers.y.to_bytes(32, "big"))}
        self.result = X25519PrivateKey.generate()
        self.result_key = age_recipient(self.result)

    def id_token(self, **changes):
        return self.issuer.token(self.sub, "biochef.login." + b64url(os.urandom(32)), **changes)

    @property
    def headers(self):
        return {"Authorization": f"Bearer {self.id_token()}"}

    def keys(self):
        nonce = documents.member_keys_nonce(self.jwk, self.result_key)
        return {"ls_aai_id": self.sub, "signing_key": self.jwk, "result_key": self.result_key,
                "binding_token": self.issuer.token(self.sub, nonce, lifetime=60)}

    def sign(self, document, key=None):
        document = {k: v for k, v in document.items() if k != "signature"}
        der = (key or self.signing).sign(documents.canonical(document), ec.ECDSA(hashes.SHA256()))
        r, s = decode_dss_signature(der)
        document["signature"] = {"alg": "ES256", "sig": b64url(r.to_bytes(32, "big")
                                                               + s.to_bytes(32, "big"))}
        return document

    def member(self, member_id):
        keys = self.keys()
        return {"member": member_id, **keys}


class MailServer:
    """A mail server, enough of one for smtplib: it keeps every email it takes, with its
    recipients. One that hangs takes the connection and never answers; a slow one waits
    before each answer, or, given {command: seconds}, before the answers to those."""

    def __init__(self, hangs=False, slow=0):
        self.mails, self.recipients = [], []
        server = self

        class Handler(socketserver.StreamRequestHandler):
            def handle(self):
                if hangs:
                    time.sleep(30)
                    return
                verb = ""
                def say(text):
                    time.sleep(slow.get(verb[:4], 0) if isinstance(slow, dict) else slow)
                    self.wfile.write(text.encode() + b"\r\n")
                say("220 mail.example.org")
                while line := self.rfile.readline():
                    verb = line.decode().strip().upper()
                    if verb.startswith(("EHLO", "HELO")):
                        say("250 mail.example.org")
                    elif verb.startswith("RCPT TO:"):
                        server.recipients.append(line.decode().strip()[8:])
                        say("250 ok")
                    elif verb == "DATA":
                        say("354 go on")
                        data = b""
                        while (part := self.rfile.readline()) != b".\r\n":
                            data += part
                        server.mails.append(message_from_bytes(data, policy=policy.default))
                        say("250 taken")
                    elif verb == "QUIT":
                        say("221 bye")
                        return
                    else:
                        say("250 ok")

        socketserver.ThreadingTCPServer.daemon_threads = True
        self.server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class Node:
    def __init__(self, name):
        self.name = name
        self.signing = Ed25519PrivateKey.generate()
        self.encryption = X25519PrivateKey.generate()
        self.recipient = age_recipient(self.encryption)

    @property
    def fingerprint(self):
        return "sha256:" + hashlib.sha256(self.recipient.encode()).hexdigest()

    def decide(self, decision_id, subject_hash, *, action="approve", study=None,
               reason=None, at=None, key=None):
        """On a version, or on a workflow of the version whose digest is `study`."""
        subject = "workflow_version" if study else "study_version"
        decision = {
            "schema": documents.DECISION_SCHEMA, "node": self.name, "subject_type": subject,
            "subject_id": str(decision_id), "subject_hash": subject_hash, "action": action,
            "user": "dm", "comment": None, "reason": reason,
            "at": at or datetime.now(timezone.utc).isoformat(),
        }
        if subject == "study_version" and action == "approve":
            decision["dac_confirmed"] = True
        if study:
            decision["study_digest"] = study
        signature = b64url((key or self.signing).sign(documents.canonical(decision)))
        return {"decision_id": decision_id, "decision": decision, "signature": signature}


class Sites:
    """The node keys, as the site list would give them."""

    def __init__(self, *nodes):
        self.nodes = {node.name: node.signing.public_key() for node in nodes}
        self.down = False

    def node_key(self, name):
        if self.down:
            raise NoSiteList("the registry is down")
        return self.nodes.get(name)


def sealed(text_):
    return {"enc": "age-x25519", "ciphertext": base64.b64encode(text_.encode()).decode()}


def sha256_b64(token):
    return "sha256:" + hashlib.sha256(base64.b64decode(token["ciphertext"])).hexdigest()


class StudiesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.issuer = Issuer()
        cls.other_issuer = Issuer("other")

    @classmethod
    def tearDownClass(cls):
        cls.issuer.close()
        cls.other_issuer.close()

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        url = os.environ.get("STUDIES_TEST_DATABASE_URL")
        if url:
            engine = create_engine(url)
            with engine.begin() as connection:
                connection.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public"))
            engine.dispose()
        else:
            url = f"sqlite:///{self.folder}/studies.db"
        self.statement_key = Ed25519PrivateKey.generate()
        (self.folder / "statement.pem").write_bytes(self.statement_key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption()))
        self.settings = Settings(
            database_url=url, oidc_issuers=[self.issuer.url], oidc_audience=EDITOR,
            editor_origins=[EDITOR_ORIGIN],
            statement_key_file=self.folder / "statement.pem", keep_ended_days=30)
        migrate(self.settings)
        self.database = db.Database(db.make_engine(url))
        self.addCleanup(self.database.engine.dispose)
        self.a, self.b = Node("silo-a"), Node("silo-b")
        self.sites = Sites(self.a, self.b)
        self.members = TestClient(members_app(self.settings, self.database))
        self.internal = TestClient(internal_app(self.settings, self.database, self.sites))
        self.ana, self.bruno, self.carla, self.mallory = (
            Person(self.issuer, sub) for sub in ("ana", "bruno", "carla", "mallory"))

    # Helpers that play the editor

    def call(self, person, method, path, body=None, status=None):
        answer = self.members.request(method, API + path, json=body, headers=person.headers)
        if status is not None:
            self.assertEqual(answer.status_code, status, answer.text)
        return answer

    def draft(self, person=None, **changes):
        person = person or self.ana
        document = {"schema": documents.DRAFT_SCHEMA, "goal": "Count reads",
                    "nodes": [{"node": "silo-a", "datasets": ["a-reads"]},
                              {"node": "silo-b", "datasets": ["b-reads"]}],
                    "proposer": person.keys(), "created_at": "2026-12-18T10:00:00Z", **changes}
        return person.sign(document)

    def create(self):
        draft = self.draft()
        study_id = self.call(self.ana, "POST", "/studies", draft, 201).json()["study_id"]
        self.assertEqual(study_id, "sha256:" + hashlib.sha256(documents.canonical(draft)).hexdigest())
        return study_id

    def join_request(self, person, study_id, role="runs_jobs", **changes):
        return person.sign({"schema": documents.JOIN_REQUEST_SCHEMA, "study_id": study_id,
                            "role": role, **person.keys(), "at": "2026-12-18T10:05:00Z",
                            **changes})

    def invite(self, study_id, role="runs_jobs", email="someone@example.org"):
        """Ana invites someone, and the secret from the link the email carries."""
        made = self.call(self.ana, "POST", f"/studies/{study_id}/invitations",
                         {"email": email, "role": role}, 201).json()
        return made["link"].rsplit("/", 1)[1]

    def join(self, person, study_id, role="runs_jobs", accept=True):
        request = self.join_request(person, study_id, role)
        secret = self.invite(study_id, role, f"{person.sub}@example.org")
        digest = self.call(person, "POST", f"/studies/{study_id}/join-requests",
                           {"join_request": request, "secret": secret}, 201).json()["digest"]
        if accept:
            self.call(self.ana, "POST", f"/studies/{study_id}/join-requests/{digest}/accept",
                      status=204)
        return request, digest

    def version(self, study_id, number=1, previous=None, members=None, **changes):
        document = {
            "study_id": study_id, "version": number, "previous_digest": previous,
            "goal": "Count reads",
            "members": members if members is not None else [
                {"member": "m-01", **self.joined[self.ana]},
                {"member": "m-02", **self.joined[self.bruno]},
                {"member": "m-03", "result_key": self.carla.result_key}],
            "nodes": [{"node": "silo-a", "encryption_key": self.a.fingerprint, "datasets": ["a-reads"]},
                      {"node": "silo-b", "encryption_key": self.b.fingerprint, "datasets": ["b-reads"]}],
            "output_rules": {"aggregates_only": True, "min_count": 5, "types": ["tsv"],
                             "max_bytes": 1048576},
            "result_recipients": "submitter", "ends_at": "2030-01-01T00:00:00Z", "proposer": "m-01",
            **changes,
        }
        return self.ana.sign(document)

    def study(self, *, accept_all=True):
        """Ana's study with Bruno, Carla who only receives results, and version 1."""
        study_id = self.create()
        self.joined = {self.ana: json.loads(json.dumps(
            self.call(self.ana, "GET", f"/studies/{study_id}/draft", status=200)
            .json()["draft"]["proposer"]))}
        for person, role in ((self.bruno, "runs_jobs"), (self.carla, "receives_results")):
            request, _ = self.join(person, study_id, role, accept=accept_all)
            self.joined[person] = {k: request[k] for k in
                                   ("ls_aai_id", "signing_key", "result_key", "binding_token")}
        v1 = self.version(study_id)
        digest = self.call(self.ana, "POST", f"/studies/{study_id}/versions", v1, 201).json()["digest"]
        self.assertEqual(digest, documents.version_digest(v1))
        return study_id, v1, digest

    def acceptance(self, person, member, study_id, version, digest, nodes=("silo-a", "silo-b"),
                   at="2026-12-18T11:00:00Z", licenses=None):
        tokens = {node: sealed(f"{person.sub}-token-for-{node}-{at}") for node in nodes}
        acceptance = person.sign({"study_id": study_id, "version": version, "digest": digest,
                                  "member": member,
                                  "sealed_tokens": {n: sha256_b64(t) for n, t in tokens.items()},
                                  "licenses": licenses or {}, "at": at})
        return {"acceptance": acceptance, "sealed_tokens": tokens}

    WORKFLOW = {"nodes": [{"id": "1", "type": "inputWorkflowNode"},
                          {"id": "2", "type": "workflowNode",
                           "data": {"repo": "registry.biochef.app/biowasm/samtools@sha256:" + "a" * 64,
                                    "paramValues": {"command": "view -c"}}}],
                "edges": [{"source": "1", "sourceHandle": "out", "target": "2"}]}

    # Logging in

    def test_only_an_id_token_from_the_editors_login_is_taken(self):
        ana = self.ana
        for headers, message in (
            ({}, "No ID token"),
            ({"Authorization": "Bearer not-a-jwt"}, "Not a JWT"),
            ({"Authorization": f"Bearer {ana.id_token(audience='another-client')}"}, "Audience doesn't match"),
            ({"Authorization": f"Bearer {ana.id_token(lifetime=-120)}"}, "expired"),
            ({"Authorization": f"Bearer {ana.id_token(scope='openid')}"}, "access token"),
            ({"Authorization": f"Bearer {ana.issuer.token('ana', 'not-the-login-nonce')}"},
             "login nonce"),
            ({"Authorization": f"Bearer {self.other_issuer.token('ana', 'biochef.login.' + 'A' * 43)}"},
             "issuer this registry trusts"),
            ({"Authorization": f"Bearer {ana.id_token(key=rsa.generate_private_key(public_exponent=65537, key_size=2048))}"},
             "Signature verification failed"),
        ):
            with self.subTest(message):
                answer = self.members.get(API + "/studies", headers=headers)
                self.assertEqual(answer.status_code, 401, answer.text)
                self.assertIn(message, answer.json()["detail"])
        self.assertEqual(self.call(ana, "GET", "/studies", status=200).json(), [])

    def test_the_editor_may_call_from_its_origin_only(self):
        for origin, allowed in ((EDITOR_ORIGIN, True), ("https://elsewhere.example.org", False)):
            answer = self.members.options(API + "/studies", headers={
                "Origin": origin, "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "authorization,content-type"})
            self.assertEqual(answer.headers.get("access-control-allow-origin") == origin, allowed)

    # Drafts and joining

    def test_a_study_from_draft_to_version_one(self):
        study_id, v1, digest = self.study()
        for person, role in ((self.ana, "proposer"), (self.bruno, "member"), (self.carla, "member")):
            view = self.call(person, "GET", f"/studies/{study_id}", status=200).json()
            self.assertEqual(view["role"], role)
            self.assertEqual(view["versions"][0]["study_version"], v1)
            self.assertEqual([n["state"] for n in view["versions"][0]["nodes"]], ["pending", "pending"])
        self.assertEqual([s["role"] for s in self.call(self.bruno, "GET", "/studies", status=200).json()],
                         ["member"])
        # Someone who is not in it learns nothing, not even that it exists.
        self.assertEqual(self.call(self.mallory, "GET", f"/studies/{study_id}", status=404).json(),
                         self.call(self.mallory, "GET", f"/studies/sha256:{'0' * 64}", status=404).json())

    def test_a_draft_ties_the_proposers_keys_to_them(self):
        draft = self.draft()
        for body, message in (
            ({**draft, "goal": "Something else"}, "not signed with the proposer's signing key"),
            (self.draft(proposer={**self.ana.keys(), "result_key": self.bruno.result_key}),
             "its nonce is not the hash of these keys"),
            (self.draft(person=self.bruno), "about another person than the one calling"),
            ({**draft, "extra": 1}, "Extra inputs are not permitted"),
        ):
            with self.subTest(message):
                self.assertIn(message, self.call(self.ana, "POST", "/studies", body, 422).text)
        # Mallory brings Ana's keys and binding token, but is not Ana.
        self.assertIn("another person than the one calling",
                      self.call(self.mallory, "POST", "/studies", draft, 422).text)

    def test_a_join_request_is_the_persons_own(self):
        study_id = self.create()
        request = self.join_request(self.bruno, study_id)
        secret = self.invite(study_id)
        path = f"/studies/{study_id}/join-requests"
        for person, body, status, message in (
            (self.bruno, {**request, "role": "receives_results"}, 422, "not signed with the key it carries"),
            (self.bruno, self.join_request(self.bruno, "sha256:" + "1" * 64), 422, "another study"),
            (self.mallory, request, 422, "another person than the one calling"),
            (self.ana, self.join_request(self.ana, study_id), 409, "in the study already"),
        ):
            with self.subTest(message):
                self.assertIn(message, self.call(person, "POST", path,
                                                 {"join_request": body, "secret": secret},
                                                 status).text)
        body = {"join_request": request, "secret": secret}
        digest = self.call(self.bruno, "POST", path, body, 201).json()["digest"]
        self.assertEqual(self.call(self.bruno, "POST", path, body, 201).json()["digest"], digest)
        # Bruno sees his own; Ana sees every one; Mallory none.
        self.assertEqual(len(self.call(self.bruno, "GET", path, status=200).json()), 1)
        self.call(self.mallory, "GET", path, status=404)
        self.call(self.bruno, "POST", f"{path}/{digest}/accept", status=403)
        self.call(self.bruno, "GET", f"/studies/{study_id}", status=404)
        self.call(self.ana, "POST", f"{path}/{digest}/accept", status=204)
        self.call(self.bruno, "GET", f"/studies/{study_id}", status=200)
        # New keys mean the proposer looks again.
        self.bruno = Person(self.issuer, "bruno")
        self.call(self.bruno, "POST", path,
                  {"join_request": self.join_request(self.bruno, study_id)}, 201)
        self.assertFalse(self.call(self.ana, "GET", path, status=200).json()[0]["accepted"])

    def test_refused_or_withdrawn_join_requests_are_deleted(self):
        study_id = self.create()
        path = f"/studies/{study_id}/join-requests"
        _, digest = self.join(self.bruno, study_id, accept=False)
        self.call(self.ana, "POST", f"{path}/{digest}/refuse", status=204)
        self.assertEqual(self.call(self.ana, "GET", path, status=200).json(), [])
        self.join(self.carla, study_id, accept=False)
        self.call(self.carla, "DELETE", f"{path}/mine", status=204)
        with self.database.session() as session:
            self.assertEqual(session.scalars(db.select_one()).all(), [1])
            self.assertEqual(session.query(db.JoinRequest).count(), 0)

    def test_without_an_invitation_nobody_sees_the_draft_or_joins(self):
        study_id = self.create()
        self.call(self.mallory, "GET", f"/studies/{study_id}/draft", status=404)
        self.assertIn("not valid", self.call(
            self.mallory, "POST", f"/studies/{study_id}/join-requests",
            {"join_request": self.join_request(self.mallory, study_id)}, 404).text)
        self.call(self.ana, "POST", f"/studies/{study_id}/joining", {"open": True}, 404)
        self.call(self.ana, "GET", f"/studies/{study_id}/draft", status=200)
        self.assertNotIn("open_to_join", self.call(self.ana, "GET", f"/studies/{study_id}",
                                                   status=200).json())

    # Versions

    def test_versions_only_go_forward_signed_by_the_proposer(self):
        study_id, v1, digest = self.study()
        path = f"/studies/{study_id}/versions"
        self.call(self.ana, "POST", path, v1, 201)
        for person, body, status, message in (
            (self.bruno, self.version(study_id, 2, digest), 403, "only the proposer"),
            (self.ana, {**v1, "goal": "changed"}, 409, "versions never change"),
            (self.ana, self.version(study_id, 3, digest), 409, "the next version is 2"),
            (self.ana, self.version(study_id, 2, "sha256:" + "2" * 64), 409, "previous_digest"),
            (self.ana, {**self.version(study_id, 2, digest), "goal": "x"}, 422,
             "not signed with the proposer's signing key"),
            (self.ana, self.version("sha256:" + "3" * 64, 2, digest), 422, "another study"),
        ):
            with self.subTest(message):
                self.assertIn(message, self.call(person, "POST", path, body, status).text)
        self.call(self.ana, "POST", path, self.version(study_id, 2, digest), 201)

    def test_a_version_lists_only_who_joined_with_those_keys(self):
        study_id = self.create()
        self.joined = {self.ana: self.ana.keys()}
        request, _ = self.join(self.bruno, study_id)
        self.joined[self.bruno] = {k: request[k] for k in
                                   ("ls_aai_id", "signing_key", "result_key", "binding_token")}
        self.join(self.carla, study_id, "receives_results", accept=False)
        draft_keys = self.call(self.ana, "GET", f"/studies/{study_id}/draft", status=200).json()["draft"]["proposer"]
        ana = {"member": "m-01", **draft_keys}
        path = f"/studies/{study_id}/versions"
        for members, message in (
            ([ana, {"member": "m-02", **self.mallory.keys()}], "m-02 has no accepted join request"),
            ([ana, {"member": "m-03", "result_key": self.carla.result_key}], "m-03 has no accepted"),
            ([ana, {"member": "m-02", "result_key": self.bruno.result_key}], "m-02 has no accepted"),
            ([{"member": "m-01", **self.ana.keys(), "signing_key": self.bruno.jwk}, self.joined[self.bruno] | {"member": "m-02"}],
             "the proposer is listed with other keys"),
        ):
            with self.subTest(message):
                body = self.version(study_id, members=members)
                self.assertIn(message, self.call(self.ana, "POST", path, body, 422).text)
        self.call(self.ana, "POST", path, self.version(study_id, members=[ana, {"member": "m-02", **self.joined[self.bruno]}]), 201)

    # Acceptances and workflows

    def test_each_member_accepts_for_themselves(self):
        study_id, v1, digest = self.study()
        path = f"/studies/{study_id}/versions/1/acceptances"
        good = self.acceptance(self.bruno, "m-02", study_id, 1, digest)
        wrong_token = copy.deepcopy(good)
        wrong_token["sealed_tokens"]["silo-a"] = sealed("another")
        for person, body, status, message in (
            (self.ana, good, 403, "another member's"),
            (self.bruno, self.acceptance(self.bruno, "m-01", study_id, 1, digest), 403, "another member's"),
            (self.bruno, self.acceptance(self.bruno, "m-09", study_id, 1, digest), 422,
             "m-09 is not a member of this version"),
            (self.carla, {"acceptance": self.bruno.sign({
                k: v for k, v in self.acceptance(self.carla, "m-03", study_id, 1, digest, nodes=())
                ["acceptance"].items() if k != "signature"}), "sealed_tokens": {}}, 422,
             "not signed with the member's signing key"),
            (self.carla, self.acceptance(self.carla, "m-03", study_id, 1, digest, nodes=(),
                                         licenses={"silo-c": []}), 422,
             "licenses for a node the version does not name"),
            (self.mallory, good, 404, "no such study"),
            (self.bruno, self.acceptance(self.bruno, "m-02", study_id, 1, "sha256:" + "4" * 64), 422,
             "another digest"),
            (self.bruno, wrong_token, 422, "not the one the acceptance names"),
            (self.bruno, {**good, "acceptance": {**good["acceptance"], "at": "2026-12-18T12:00:00Z"}},
             422, "not signed with the member's signing key"),
        ):
            with self.subTest(message):
                self.assertIn(message, self.call(person, "POST", path, body, status).text)
        self.call(self.bruno, "POST", path, good, 204)
        self.call(self.bruno, "POST", path, good, 204)
        older = self.acceptance(self.bruno, "m-02", study_id, 1, digest, at="2026-12-18T10:59:00Z")
        self.assertIn("later acceptance", self.call(self.bruno, "POST", path, older, 409).text)
        newer = self.acceptance(self.bruno, "m-02", study_id, 1, digest, at="2026-12-18T11:30:00Z")
        self.call(self.bruno, "POST", path, newer, 204)
        view = self.call(self.carla, "GET", f"/studies/{study_id}", status=200).json()
        self.assertEqual(view["versions"][0]["acceptances"], [newer["acceptance"]])
        self.assertNotIn("ciphertext", json.dumps(view))

    def test_who_only_receives_results_accepts_too_with_no_token(self):
        study_id, v1, digest = self.study()
        license_ = {"silo-a": [{"id": 1, "digest": "sha256:" + "5" * 64}]}
        body = self.acceptance(self.carla, "m-03", study_id, 1, digest, nodes=(), licenses=license_)
        self.call(self.carla, "POST", f"/studies/{study_id}/versions/1/acceptances", body, 204)
        view = self.call(self.ana, "GET", f"/studies/{study_id}", status=200).json()
        self.assertEqual(view["versions"][0]["acceptances"], [body["acceptance"]])
        for node in ("silo-a", "silo-b"):
            self.assertEqual(self.internal.get(f"{INTERNAL}/nodes/{node}/pending").json()["acceptances"],
                             [{"study_id": study_id, "version": 1, "member": "m-03"}])
            self.assertEqual(self.internal.get(
                f"{INTERNAL}/nodes/{node}/studies/{study_id}/versions/1/acceptances").json(),
                [{"acceptance": body["acceptance"]}])

    def test_workflows_are_added_by_members_who_run_jobs(self):
        study_id, v1, digest = self.study()
        body = {"study_version": 1, "workflow": self.WORKFLOW}
        path = f"/studies/{study_id}/workflows"
        self.call(self.carla, "POST", path, body, 403)
        self.call(self.mallory, "POST", path, body, 404)
        self.call(self.bruno, "POST", path, {"study_version": 2, "workflow": self.WORKFLOW}, 404)
        added = self.call(self.bruno, "POST", path, body, 201).json()["digest"]
        self.assertEqual(added, documents.digest(self.WORKFLOW))
        self.assertEqual(self.call(self.ana, "POST", path, body, 201).json()["digest"], added)
        self.call(self.carla, "POST", f"{path}/{added}/withdraw", status=403)
        self.call(self.ana, "POST", f"{path}/{added}/withdraw", status=204)
        self.assertTrue(self.call(self.bruno, "GET", f"/studies/{study_id}", status=200)
                        .json()["workflows"][0]["withdrawn"])

    # The coordinator's side

    def test_only_the_coordinator_calls_its_api(self):
        for name in ("studies", "coordinator", "stranger"):
            certificate(self.folder, name)
        settings = self.settings.model_copy(update={
            "internal_cert_file": self.folder / "studies.pem",
            "internal_key_file": self.folder / "studies.key",
            "coordinator_cert_file": self.folder / "coordinator.pem"})
        with self.assertRaisesRegex(RuntimeError, "STUDIES_COORDINATOR_CERT_FILE required"):
            mutual_tls(settings.model_copy(update={"coordinator_cert_file": None}))
        server = uvicorn.Server(uvicorn.Config(
            internal_app(settings, self.database, self.sites), host="127.0.0.1", port=0,
            log_level="critical", **mutual_tls(settings)))
        thread = threading.Thread(target=server.run)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(setattr, server, "should_exit", True)
        while not server.started:
            self.assertTrue(thread.is_alive())
            time.sleep(0.01)
        port = server.servers[0].sockets[0].getsockname()[1]

        def call(name):
            pair = name and (str(self.folder / f"{name}.pem"), str(self.folder / f"{name}.key"))
            return requests.get(f"https://localhost:{port}{INTERNAL}/nodes/silo-a/pending",
                                cert=pair, verify=str(self.folder / "studies.pem"), timeout=10)
        self.assertEqual(call("coordinator").status_code, 200)
        for name in (None, "stranger", "studies"):
            with self.subTest(name), self.assertRaises(requests.ConnectionError):
                call(name)
        self.assertTrue(answers_over_tls(settings, port))
        self.assertFalse(answers_over_tls(settings.model_copy(update={
            "internal_cert_file": self.folder / "stranger.pem"}), port))

    def test_each_node_gets_what_is_before_it_and_its_own_tokens(self):
        study_id, v1, digest = self.study()
        self.call(self.ana, "POST", f"/studies/{study_id}/versions/1/acceptances",
                  self.acceptance(self.ana, "m-01", study_id, 1, digest), 204)
        self.call(self.bruno, "POST", f"/studies/{study_id}/versions/1/acceptances",
                  self.acceptance(self.bruno, "m-02", study_id, 1, digest, nodes=("silo-b",)), 204)
        workflow = self.call(self.bruno, "POST", f"/studies/{study_id}/workflows",
                             {"study_version": 1, "workflow": self.WORKFLOW}, 201).json()["digest"]
        pending = self.internal.get(INTERNAL + "/nodes/silo-a/pending").json()
        self.assertEqual(pending["pending_approvals"], [
            {"kind": "study", "study_id": study_id, "version": 1, "digest": digest},
            {"kind": "workflow", "study_id": study_id, "version": 1, "digest": workflow}])
        self.assertEqual([entry["member"] for entry in pending["acceptances"]], ["m-01", "m-02"])
        self.assertEqual(len(self.internal.get(INTERNAL + "/nodes/silo-b/pending").json()["acceptances"]), 2)
        self.assertEqual(self.internal.get(INTERNAL + "/nodes/silo-c/pending").json(),
                         {"pending_approvals": [], "acceptances": [], "ends": []})
        node = f"{INTERNAL}/nodes/silo-a/studies/{study_id}/versions/1"
        self.assertEqual(self.internal.get(node).json(), v1)
        self.assertEqual(self.internal.get(f"{INTERNAL}/nodes/silo-c/studies/{study_id}/versions/1").status_code, 404)
        tokens = self.internal.get(node + "/acceptances").json()
        self.assertEqual([(t["acceptance"]["member"], "sealed_token" in t) for t in tokens],
                         [("m-01", True), ("m-02", False)])
        self.assertEqual(sha256_b64(tokens[0]["sealed_token"]),
                         tokens[0]["acceptance"]["sealed_tokens"]["silo-a"])
        joining = self.internal.get(node + "/joining").json()
        self.assertEqual(documents.study_id_of(joining["draft"]), study_id)
        self.assertEqual(sorted(j["ls_aai_id"] for j in joining["join_requests"]), ["bruno", "carla"])
        self.assertEqual(self.internal.get(f"{INTERNAL}/nodes/silo-a/workflows/{workflow}").json(),
                         self.WORKFLOW)

    def test_a_decision_is_kept_only_as_the_node_signed_it(self):
        study_id, v1, digest = self.study()
        approval = self.a.decide(7, digest)
        for body, status, message in (
            ({**approval, "signature": self.a.decide(8, digest)["signature"]}, 422, "not signed with the node's key"),
            (self.a.decide(7, digest, key=self.b.signing), 422, "not signed with the node's key"),
            (Node("silo-c").decide(1, digest), 422, "silo-c is not on the site list"),
            (self.a.decide(9, "sha256:" + "5" * 64), 404, "no version with this digest"),
            (self.a.decide(9, "sha256:" + "5" * 64, study=digest), 404, "no workflow"),
            (self.a.decide(9, digest, study="sha256:" + "5" * 64), 404, "no version with this digest"),
        ):
            with self.subTest(message):
                answer = self.internal.post(INTERNAL + "/decisions", json=body)
                self.assertEqual(answer.status_code, status, answer.text)
                self.assertIn(message, answer.text)
        self.assertEqual(self.internal.post(INTERNAL + "/decisions", json=approval).status_code, 204)
        self.assertEqual(self.internal.post(INTERNAL + "/decisions", json=approval).status_code, 204)
        other = self.a.decide(7, digest, action="refuse")
        self.assertEqual(self.internal.post(INTERNAL + "/decisions", json=other).status_code, 409)
        self.assertEqual(self.internal.get(INTERNAL + "/nodes/silo-a/pending").json()["pending_approvals"], [])
        nodes = self.call(self.bruno, "GET", f"/studies/{study_id}", status=200).json()["versions"][0]["nodes"]
        self.assertEqual([n["state"] for n in nodes], ["approved", "pending"])
        # The editor checks the signature itself, against the site list.
        kept = nodes[0]["decisions"][0]
        self.assertTrue(documents.ed25519_valid(self.a.signing.public_key(), kept["decision"],
                                                kept["signature"]))

    def test_one_workflow_in_two_studies_is_decided_for_each(self):
        def workflows(study_id):
            view = self.call(self.ana, "GET", f"/studies/{study_id}", status=200).json()
            return [n["state"] for n in view["workflows"][0]["nodes"]]

        def pending():
            return [(p["study_id"], p["kind"]) for p in self.internal.get(
                INTERNAL + "/nodes/silo-a/pending").json()["pending_approvals"]]

        first, _, first_digest = self.study()
        second = self.call(self.ana, "POST", "/studies", self.draft(goal="Count reads, again"),
                           201).json()["study_id"]
        v1 = self.version(second, members=[{"member": "m-01", **self.joined[self.ana]}])
        second_digest = self.call(self.ana, "POST", f"/studies/{second}/versions", v1,
                                  201).json()["digest"]
        for study_id in (first, second):
            workflow = self.call(self.ana, "POST", f"/studies/{study_id}/workflows",
                                 {"study_version": 1, "workflow": self.WORKFLOW}, 201).json()["digest"]
        self.internal.post(INTERNAL + "/decisions", json=self.a.decide(1, first_digest))
        self.internal.post(INTERNAL + "/decisions", json=self.a.decide(2, second_digest))
        # The newer study first: the decision says which one it is for.
        approve = self.a.decide(3, workflow, study=second_digest)
        self.assertEqual(self.internal.post(INTERNAL + "/decisions", json=approve).status_code, 204)
        self.assertEqual(pending(), [(first, "workflow")])
        self.assertEqual((workflows(first), workflows(second)), (["pending", "pending"], ["approved", "pending"]))
        for decision_id, study, action in ((4, first_digest, "approve"), (5, second_digest, "withdraw")):
            body = self.a.decide(decision_id, workflow, study=study, action=action)
            self.assertEqual(self.internal.post(INTERNAL + "/decisions", json=body).status_code, 204)
        self.assertEqual(pending(), [])
        self.assertEqual((workflows(first), workflows(second)), (["approved", "pending"], ["withdrawn", "pending"]))
        nameless = self.a.decide(6, workflow, study=first_digest)
        del nameless["decision"]["study_digest"]
        nameless["signature"] = b64url(self.a.signing.sign(documents.canonical(nameless["decision"])))
        answer = self.internal.post(INTERNAL + "/decisions", json=nameless)
        self.assertEqual(answer.status_code, 422)
        self.assertIn("study_digest", answer.text)

    def test_with_no_site_list_in_date_no_decision_is_taken(self):
        study_id, v1, digest = self.study()
        self.sites.down = True
        answer = self.internal.post(INTERNAL + "/decisions", json=self.a.decide(1, digest))
        self.assertEqual(answer.status_code, 503)
        self.assertEqual(answer.headers["retry-after"], "60")

    def test_approving_a_newer_version_takes_older_ones_off_the_list(self):
        study_id, v1, digest = self.study()
        v2 = self.version(study_id, 2, digest, goal="Count reads again")
        digest2 = self.call(self.ana, "POST", f"/studies/{study_id}/versions", v2, 201).json()["digest"]
        self.assertEqual([p["version"] for p in self.internal.get(INTERNAL + "/nodes/silo-a/pending")
                          .json()["pending_approvals"]], [1, 2])
        self.internal.post(INTERNAL + "/decisions", json=self.a.decide(1, digest2))
        self.assertEqual(self.internal.get(INTERNAL + "/nodes/silo-a/pending").json()["pending_approvals"], [])
        self.internal.post(INTERNAL + "/decisions", json=self.b.decide(1, digest))
        self.internal.post(INTERNAL + "/decisions", json=self.b.decide(
            2, digest, action="withdraw", reason="superseded"))
        view = self.call(self.ana, "GET", f"/studies/{study_id}", status=200).json()
        self.assertEqual([n["state"] for n in view["versions"][0]["nodes"]], ["pending", "superseded"])

    def test_the_statement_names_the_newest_version_and_is_signed_by_the_registry(self):
        study_id, v1, digest = self.study()
        path = f"{INTERNAL}/studies/{study_id}/statement"
        first = self.internal.get(path).json()
        statement = first["statement"]
        self.assertEqual((statement["schema"], statement["version"], statement["digest"]),
                         (documents.STATEMENT_SCHEMA, 1, digest))
        self.assertEqual(datetime.fromisoformat(statement["expires_at"])
                         - datetime.fromisoformat(statement["signed_at"]), timedelta(hours=1))
        self.assertTrue(documents.ed25519_valid(self.statement_key.public_key(), statement,
                                                first["signature"]))
        self.assertEqual(self.internal.get(path).json(), first)
        self.assertEqual(self.call(self.bruno, "GET", f"/studies/{study_id}", status=200)
                         .json()["statement"], first)
        v2 = self.version(study_id, 2, digest)
        self.call(self.ana, "POST", f"/studies/{study_id}/versions", v2, 201)
        self.assertEqual(self.internal.get(path).json()["statement"]["version"], 2)
        self.assertEqual(self.internal.get(f"{INTERNAL}/studies/sha256:{'6' * 64}/statement").status_code, 404)

    # The end of a study

    def test_an_ended_study_takes_nothing_and_goes_after_its_keep_period(self):
        study_id, v1, digest = self.study()
        with self.database.session() as session:
            study = session.get(db.Study, study_id)
            study.ends_at = datetime.now(timezone.utc) - timedelta(days=1)
            study.delete_after = datetime.now(timezone.utc) + timedelta(days=29)
        accept = self.acceptance(self.bruno, "m-02", study_id, 1, digest)
        self.assertIn("ended", self.call(self.bruno, "POST",
                                         f"/studies/{study_id}/versions/1/acceptances", accept, 409).text)
        self.assertEqual(self.internal.get(INTERNAL + "/nodes/silo-a/pending").json()["pending_approvals"], [])
        self.call(self.bruno, "GET", f"/studies/{study_id}", status=200)
        with self.database.session() as session:
            self.assertEqual(registry.expire(session, datetime.now(timezone.utc)), 0)
            self.assertEqual(registry.expire(session, datetime.now(timezone.utc) + timedelta(days=30)), 1)
        self.call(self.bruno, "GET", f"/studies/{study_id}", status=404)
        with self.database.session() as session:
            for table in (db.Version, db.VersionNode, db.JoinRequest, db.Acceptance):
                self.assertEqual(session.query(table).count(), 0, table.__tablename__)

    # A study's name and dates, a workflow's name and drawing, and asking its nodes later

    CANVAS = {"nodes": [{"id": "2", "position": {"x": 120.5, "y": 40}}], "viewport": {"zoom": 1}}

    def named_keys(self, person, name):
        """Keys whose binding token carries the person's name, as LS Login's profile gives it."""
        nonce = documents.member_keys_nonce(person.jwk, person.result_key)
        return {**person.keys(), "binding_token": person.issuer.token(person.sub, nonce,
                                                                      lifetime=60, name=name)}

    def listed(self, person):
        return self.call(person, "GET", "/studies", status=200).json()

    def pending(self, node="silo-a"):
        return [(p["kind"], p["digest"]) for p in self.internal.get(
            f"{INTERNAL}/nodes/{node}/pending").json()["pending_approvals"]]

    def add(self, person, study_id, status=201, **body):
        return self.call(person, "POST", f"/studies/{study_id}/workflows",
                         {"study_version": 1, "workflow": self.WORKFLOW, **body}, status)

    def ended(self, study_id):
        with self.database.session() as session:
            session.get(db.Study, study_id).ends_at = datetime.now(timezone.utc) - timedelta(days=1)

    def test_the_list_shows_the_name_dates_nodes_and_proposer(self):
        draft = self.draft(name="Allele frequency", starts_at="2027-01-04T09:00:00Z",
                           proposer=self.named_keys(self.ana, "Ana Silva"))
        study_id = self.call(self.ana, "POST", "/studies", draft, 201).json()["study_id"]
        self.joined = {self.ana: draft["proposer"]}
        listed = self.listed(self.ana)
        self.assertEqual({k: listed[0][k] for k in ("name", "starts_at", "nodes", "proposer_name")},
                         {"name": "Allele frequency", "starts_at": "2027-01-04T09:00:00Z",
                          "nodes": ["silo-a", "silo-b"], "proposer_name": "Ana Silva"})
        ana = [{"member": "m-01", **self.joined[self.ana]}]
        path = f"/studies/{study_id}/versions"
        # A version with its own name and nodes is what the list shows from then on.
        v1 = self.version(study_id, members=ana, name="Allele frequency, Europe",
                          nodes=[{"node": "silo-b", "encryption_key": self.b.fingerprint,
                                  "datasets": ["b-reads"]}])
        digest = self.call(self.ana, "POST", path, v1, 201).json()["digest"]
        self.assertEqual({k: self.listed(self.ana)[0][k] for k in ("name", "starts_at", "nodes")},
                         {"name": "Allele frequency, Europe", "starts_at": "2027-01-04T09:00:00Z",
                          "nodes": ["silo-b"]})
        # One with no name gives the draft's back.
        self.call(self.ana, "POST", path, self.version(study_id, 2, digest, members=ana), 201)
        self.assertEqual(self.listed(self.ana)[0]["name"], "Allele frequency")
        view = self.call(self.ana, "GET", f"/studies/{study_id}", status=200).json()
        self.assertEqual([datetime.fromisoformat(v["stored_at"]).tzinfo for v in view["versions"]],
                         [timezone.utc, timezone.utc])

    def test_a_study_with_no_name_lists_none(self):
        self.study()
        listed = self.listed(self.ana)[0]
        self.assertEqual((listed["name"], listed["starts_at"], listed["proposer_name"]),
                         (None, None, None))

    def test_a_name_is_one_plain_line(self):
        for name in ("", "Two\nlines", " Allele frequency", "Allele frequency ", "x" * 201,
                     "Allele\u202efrequency", "Allele\u200bfrequency", "Allele\u2028frequency",
                     "Allele\tfrequency"):
            with self.subTest(name=name):
                self.call(self.ana, "POST", "/studies", self.draft(name=name), 422)
        self.call(self.ana, "POST", "/studies", self.draft(starts_at="2027-01-04T09:00:00"), 422)
        self.call(self.ana, "POST", "/studies", self.draft(name="x" * 200), 201)
        study_id, _, digest = self.study()
        for name in ("Two\nlines", "Allele\u202efrequency"):
            with self.subTest(version=name):
                self.call(self.ana, "POST", f"/studies/{study_id}/versions",
                          self.version(study_id, 2, digest, name=name), 422)

    def test_a_name_changed_after_signing_is_refused(self):
        draft = self.draft(name="Allele frequency")
        self.assertIn("not signed", self.call(self.ana, "POST", "/studies",
                                              {**draft, "name": "Something else"}, 422).text)
        study_id, _, digest = self.study()
        v2 = self.version(study_id, 2, digest, name="Allele frequency")
        self.assertIn("not signed", self.call(self.ana, "POST", f"/studies/{study_id}/versions",
                                              {**v2, "name": "Something else"}, 422).text)
        self.assertIn("not signed", self.call(self.ana, "POST", f"/studies/{study_id}/versions",
                                              {**v2, "starts_at": "2027-01-01T00:00:00Z"}, 422).text)

    def test_someone_still_waiting_sees_the_draft(self):
        study_id, _, digest = self.study()
        self.join(self.mallory, study_id, accept=False)
        self.call(self.ana, "POST", f"/studies/{study_id}/versions",
                  self.version(study_id, 2, digest, name="Rare variants"), 201)
        self.assertEqual(self.listed(self.bruno)[0]["name"], "Rare variants")
        self.assertIsNone(self.listed(self.mallory)[0]["name"])

    # A workflow's name and drawing

    def test_about_is_kept_as_sent_and_is_not_in_the_digest(self):
        study_id, _, _ = self.study()
        about = {"name": "Allele frequency", "canvas": self.CANVAS}
        digest = self.add(self.bruno, study_id, about=about).json()["digest"]
        self.assertEqual(digest, documents.digest(self.WORKFLOW))
        # Sent again, by anyone, it keeps the first name and drawing.
        again = {"name": "Renamed", "canvas": {}}
        self.assertEqual(self.add(self.ana, study_id, about=again).json()["digest"], digest)
        workflow = self.call(self.carla, "GET", f"/studies/{study_id}", status=200).json()["workflows"][0]
        self.assertEqual(workflow["about"], about)
        self.assertEqual(workflow["added_by"], "m-02")
        self.assertEqual(workflow["asked_at"], workflow["added_at"])
        self.assertEqual(datetime.fromisoformat(workflow["added_at"]).tzinfo, timezone.utc)
        # Nodes get the workflow alone.
        self.assertEqual(self.internal.get(f"{INTERNAL}/nodes/silo-a/workflows/{digest}").json(),
                         self.WORKFLOW)

    def test_about_is_checked(self):
        study_id, _, _ = self.study()
        big = {"name": "Big", "canvas": {"blob": "x" * documents.MAX_CANVAS_BYTES}}
        for about, message in (
            (big, "over 262144 bytes"),
            ({"name": "A", "canvas": {}, "author": "Ana"}, "Extra inputs are not permitted"),
            ({"name": "A"}, "Field required"),
            ({"name": "Two\nlines", "canvas": {}}, "one line"),
            ({"name": "A", "canvas": []}, "valid dictionary"),
        ):
            with self.subTest(message):
                self.assertIn(message, self.add(self.bruno, study_id, 422, about=about).text)
        self.add(self.bruno, study_id, 422, ask="yes")
        just_under = {"name": "Big", "canvas": {"blob": "x" * (documents.MAX_CANVAS_BYTES - 11)}}
        self.assertEqual(len(documents.canonical(just_under["canvas"])), documents.MAX_CANVAS_BYTES)
        self.add(self.bruno, study_id, about=just_under)

    def test_a_document_nested_too_deep_is_refused(self):
        """Kept, it could not be sent back, and nobody would open the study again."""
        def nested(levels):
            value = "x"
            for _ in range(levels):
                value = {"a": value}
            return value
        study_id, _, _ = self.study()
        tool = self.WORKFLOW["nodes"][1]
        deep = {"nodes": [{**tool, "data": {**tool["data"], "paramValues": nested(300)}}], "edges": []}
        self.assertIn("levels", self.add(self.bruno, study_id, 422, workflow=deep).text)
        self.assertIn("levels", self.add(self.bruno, study_id, 422,
                                         about={"name": "Deep", "canvas": nested(300)}).text)
        about = {"name": "Not so deep", "canvas": nested(50)}
        self.add(self.bruno, study_id, about=about)
        view = self.call(self.ana, "GET", f"/studies/{study_id}", status=200).json()
        self.assertEqual(view["workflows"][0]["about"], about)

    def test_added_by_is_gone_once_that_person_is_not_in_the_study(self):
        study_id, _, _ = self.study()
        self.add(self.bruno, study_id)

        def added_by():
            return self.call(self.ana, "GET", f"/studies/{study_id}",
                             status=200).json()["workflows"][0]["added_by"]
        self.assertEqual(added_by(), "m-02")
        # Asking again, with the same keys and role, puts him back to waiting for the proposer.
        self.call(self.bruno, "POST", f"/studies/{study_id}/join-requests",
                  {"join_request": self.join_request(self.bruno, study_id,
                                                     at="2026-12-18T12:00:00Z")}, 201)
        self.assertIsNone(added_by())
        self.call(self.bruno, "DELETE", f"/studies/{study_id}/join-requests/mine", status=204)
        self.assertIsNone(added_by())

    # Asking the nodes

    def test_a_workflow_shared_without_asking_reaches_no_node_until_asked(self):
        study_id, _, version = self.study()
        digest = self.add(self.bruno, study_id, ask=False).json()["digest"]
        self.assertEqual(self.pending(), [("study", version)])
        self.assertEqual(self.internal.get(f"{INTERNAL}/nodes/silo-a/workflows/{digest}").status_code, 404)
        view = self.call(self.ana, "GET", f"/studies/{study_id}", status=200).json()
        self.assertIsNone(view["workflows"][0]["asked_at"])
        # The member who shared it, or another who runs jobs, asks.
        self.call(self.ana, "POST", f"/studies/{study_id}/workflows/{digest}/ask", status=204)
        self.assertEqual(self.pending(), [("study", version), ("workflow", digest)])
        asked = self.call(self.ana, "GET", f"/studies/{study_id}", status=200).json()["workflows"][0]["asked_at"]
        self.call(self.bruno, "POST", f"/studies/{study_id}/workflows/{digest}/ask", status=204)
        self.assertEqual(self.call(self.ana, "GET", f"/studies/{study_id}", status=200)
                         .json()["workflows"][0]["asked_at"], asked)
        # Sending it again with ask false never takes the request back.
        self.add(self.bruno, study_id, ask=False)
        self.assertEqual(self.pending(), [("study", version), ("workflow", digest)])

    def test_sending_it_again_without_ask_false_asks(self):
        study_id, _, version = self.study()
        digest = self.add(self.bruno, study_id, ask=False).json()["digest"]
        self.add(self.bruno, study_id, ask=False)
        self.assertEqual(self.pending("silo-b"), [("study", version)])
        self.add(self.bruno, study_id)
        self.assertEqual(self.pending("silo-b"), [("study", version), ("workflow", digest)])

    def test_a_withdrawn_workflow_is_not_taken_again(self):
        study_id, _, version = self.study()
        digest = self.add(self.bruno, study_id, ask=False).json()["digest"]
        self.call(self.bruno, "POST", f"/studies/{study_id}/workflows/{digest}/withdraw", status=204)
        for ask in (True, False):
            self.assertIn("withdrawn", self.add(self.bruno, study_id, 409, ask=ask).text)
        self.assertEqual(self.pending(), [("study", version)])
        self.assertEqual(self.internal.get(f"{INTERNAL}/nodes/silo-a/workflows/{digest}").status_code, 404)

    def test_who_cannot_ask(self):
        study_id, _, _ = self.study()
        digest = self.add(self.bruno, study_id, ask=False).json()["digest"]
        path = f"/studies/{study_id}/workflows"
        self.call(self.mallory, "POST", f"{path}/{digest}/ask", status=404)
        self.call(self.carla, "POST", f"{path}/{digest}/ask", status=403)
        self.call(self.ana, "POST", f"{path}/sha256:{'7' * 64}/ask", status=404)
        self.call(self.ana, "POST", f"{path}/{digest}/withdraw", status=204)
        self.assertIn("withdrawn", self.call(self.bruno, "POST", f"{path}/{digest}/ask", status=409).text)
        other = self.add(self.bruno, study_id, ask=False, workflow={**self.WORKFLOW, "edges": []})
        self.ended(study_id)
        self.assertIn("ended", self.call(self.bruno, "POST",
                                         f"{path}/{other.json()['digest']}/ask", status=409).text)
        self.assertEqual(self.pending(), [])

    # Invitations

    def with_mail(self, hangs=False, slow=0):
        """The members' API with a mail server that sends invitations."""
        server = MailServer(hangs, slow)
        self.addCleanup(server.close)
        self.members = TestClient(members_app(self.settings.model_copy(update={
            "smtp_host": "127.0.0.1", "smtp_port": server.port, "smtp_tls": "none",
            "mail_from": "studies@example.org"}), self.database))
        return server

    def waiting(self, person, **claims):
        token = person.id_token(**claims)
        answer = self.members.get(API + "/invitations", headers={"Authorization": f"Bearer {token}"})
        self.assertEqual(answer.status_code, 200, answer.text)
        return answer.json()

    def invitation_rows(self):
        with self.database.session() as session:
            return [(row.email, row.used_at is not None) for row in
                    session.query(db.Invitation).order_by(db.Invitation.id)]

    def test_from_an_emailed_invitation_to_confirmation(self):
        server = self.with_mail()
        draft = self.draft(name="Allele frequencies in adults",
                           proposer=self.named_keys(self.ana, "Researcher A"))
        study_id = self.call(self.ana, "POST", "/studies", draft, 201).json()["study_id"]
        path = f"/studies/{study_id}"
        made = self.call(self.ana, "POST", f"{path}/invitations",
                         {"email": "Bruno@Example.org", "role": "runs_jobs"}, 201).json()
        self.assertTrue(made["emailed"])
        self.assertEqual(self.call(self.ana, "GET", f"{path}/invitations",
                                   status=200).json()[0]["state"], "sent")
        self.assertEqual(server.recipients, ["<bruno@example.org>"])
        email = server.mails[0]
        self.assertEqual(email["Subject"],
                         'Researcher A invites you to the study "Allele frequencies in adults"')
        body = email.get_content()
        until = datetime.fromisoformat(made["expires_at"])
        self.assertIn(f"It works once, until {until.day} {mail.MONTHS[until.month - 1]} "
                      f"{until.year} at {until:%H:%M} UTC.", body)
        self.assertLess(abs(email["Date"].datetime - datetime.now(timezone.utc)), timedelta(minutes=1))
        self.assertRegex(email["Message-ID"], r"^<[^@<>]+@example\.org>$")
        self.assertIn("Your role You can run workflows in the study's nodes", body)
        self.assertIn("If you do not know Researcher A, you can ignore this email.", body)
        link = next(line for line in body.splitlines() if line.startswith("Open the invitation: "))
        self.assertEqual(link.split(": ", 1)[1], made["link"])
        self.assertTrue(made["link"].startswith(f"{EDITOR_ORIGIN}/#/invite/{study_id}/"))
        secret = made["link"].rsplit("/", 1)[1]
        self.assertEqual(len(base64.urlsafe_b64decode(secret + "=")), 32)

        self.assertEqual(self.waiting(self.bruno, email="BRUNO@example.org"), [
            {"name": "Allele frequencies in adults", "invited_by": "Researcher A",
             "expires_at": made["expires_at"]}])
        opened = self.call(self.bruno, "POST", f"{path}/invitations/open", {"secret": secret},
                           200).json()
        self.assertEqual((opened["draft"], opened["role"], opened["invited_by"]),
                         (draft, "runs_jobs", "Researcher A"))
        # Opening does not use it, nor does it let anyone read the draft.
        self.call(self.bruno, "GET", f"{path}/draft", status=404)
        request = self.join_request(self.bruno, study_id)
        # His ID token has his email, and his binding token does not: he is the same person.
        answer = self.members.post(API + f"{path}/join-requests",
                                   json={"join_request": request, "secret": secret},
                                   headers={"Authorization": "Bearer " + self.bruno.id_token(
                                       email="bruno@example.org")})
        self.assertEqual(answer.status_code, 201, answer.text)
        digest = answer.json()["digest"]
        self.call(self.bruno, "GET", f"{path}/draft", status=200)
        self.assertEqual(self.waiting(self.bruno, email="bruno@example.org"), [])
        listed = self.call(self.ana, "GET", f"{path}/invitations", status=200).json()
        self.assertEqual({k: listed[0][k] for k in ("email", "role", "state", "join_request")},
                         {"email": "bruno@example.org", "role": "runs_jobs", "state": "used",
                          "join_request": digest})
        self.assertNotIn("secret", json.dumps(listed))
        self.call(self.ana, "POST", f"{path}/join-requests/{digest}/accept", status=204)
        self.assertIsNone(self.call(self.ana, "GET", f"{path}/invitations",
                                    status=200).json()[0]["email"])

    def test_who_invites_and_what_an_invitation_takes(self):
        study_id = self.create()
        path = f"/studies/{study_id}/invitations"
        self.call(self.bruno, "POST", path, {"email": "carla@example.org", "role": "runs_jobs"}, 403)
        self.call(self.bruno, "GET", path, status=403)
        for body in ({"email": "carla@example.org"}, {"email": "carla@example.org", "role": "admin"},
                     {"email": "carla@example.org", "role": "runs_jobs", "extra": 1},
                     {"email": "not an address", "role": "runs_jobs"},
                     {"email": "carla@example.org, mallory@example.org", "role": "runs_jobs"},
                     {"email": "carla@example.org\r\nBcc: mallory@example.org", "role": "runs_jobs"}):
            with self.subTest(body):
                self.call(self.ana, "POST", path, body, 422)
        made = self.call(self.ana, "POST", path, {"email": "Carla@Example.org", "role": "runs_jobs"},
                         201).json()
        self.assertFalse(made["emailed"])
        self.assertEqual(self.call(self.ana, "GET", path, status=200).json()[0]["state"], "not_sent")
        self.assertEqual(self.invitation_rows(), [("carla@example.org", False)])
        nowhere = TestClient(members_app(self.settings.model_copy(update={"editor_origins": []}),
                                         self.database))
        answer = nowhere.post(API + path, json={"email": "carla@example.org", "role": "runs_jobs"},
                              headers=self.ana.headers)
        self.assertEqual(answer.status_code, 503, answer.text)
        self.assertIn("STUDIES_EDITOR_URL", answer.text)

    def test_an_invitation_works_once_for_its_study_role_and_week(self):
        study_id = self.create()
        path = f"/studies/{study_id}"
        secret = self.invite(study_id)
        joins = f"{path}/join-requests"
        request = self.join_request(self.bruno, study_id)
        other_study = self.call(self.ana, "POST", "/studies", self.draft(goal="Another"),
                                201).json()["study_id"]
        self.assertIn("not valid", self.call(self.bruno, "POST", f"/studies/{other_study}/join-requests",
                                             {"join_request": self.join_request(self.bruno, other_study),
                                              "secret": secret}, 404).text)
        self.assertIn("role is not the invitation's", self.call(
            self.bruno, "POST", joins, {"join_request": self.join_request(
                self.bruno, study_id, "receives_results"), "secret": secret}, 422).text)
        in_eight_days = datetime.now(timezone.utc) + timedelta(days=8)
        with mock.patch("studies.app.now", return_value=in_eight_days):
            late = self.call(self.bruno, "POST", joins, {"join_request": request, "secret": secret},
                             404).json()
            self.call(self.bruno, "POST", f"{path}/invitations/open", {"secret": secret}, 404)
        digest = self.call(self.bruno, "POST", joins, {"join_request": request, "secret": secret},
                           201).json()["digest"]
        # The same request again answers the same; another one, or another person, does not.
        self.assertEqual(self.call(self.bruno, "POST", joins,
                                   {"join_request": request, "secret": secret}, 201).json()["digest"],
                         digest)
        self.assertEqual(self.call(self.bruno, "POST", joins, {"join_request": self.join_request(
            self.bruno, study_id, at="2026-12-18T12:00:00Z"), "secret": secret}, 404).json(), late)
        self.assertEqual(self.call(self.carla, "POST", joins, {"join_request": self.join_request(
            self.carla, study_id), "secret": secret}, 404).json(), late)
        self.assertEqual(late, {"detail": "this invitation is not valid"})
        # Cancelled, or for a study that has ended.
        canceled = self.invite(study_id)
        number = self.call(self.ana, "GET", f"{path}/invitations", status=200).json()[-1]["invitation_id"]
        self.call(self.bruno, "DELETE", f"{path}/invitations/{number}", status=403)
        self.call(self.ana, "DELETE", f"{path}/invitations/{number}", status=204)
        self.call(self.ana, "DELETE", f"{path}/invitations/{number}", status=204)
        self.assertEqual(self.call(self.carla, "POST", joins, {"join_request": self.join_request(
            self.carla, study_id), "secret": canceled}, 404).json(), late)
        self.call(self.carla, "POST", f"{path}/invitations/open", {"secret": canceled}, 404)
        valid = self.invite(study_id)
        self.ended(study_id)
        self.assertIn("ended", self.call(self.carla, "POST", joins, {"join_request": self.join_request(
            self.carla, study_id), "secret": valid}, 409).text)
        self.assertIn("ended", self.call(self.ana, "POST", f"{path}/invitations",
                                         {"email": "carla@example.org", "role": "runs_jobs"}, 409).text)
        self.call(self.mallory, "POST", f"{path}/invitations/open", {"secret": "x" * 43}, 404)

    def test_two_requests_at_once_with_one_secret_make_one(self):
        study_id = self.create()
        secret = self.invite(study_id)
        clients = [TestClient(members_app(self.settings, self.database)) for _ in range(2)]
        answers = [None, None]

        def join(index, person):
            answers[index] = clients[index].post(
                API + f"/studies/{study_id}/join-requests",
                json={"join_request": self.join_request(person, study_id), "secret": secret},
                headers=person.headers)
        # Both have found the invitation valid before either uses it.
        both = threading.Barrier(2, timeout=5)
        valid = registry._valid

        def found(*args):
            row = valid(*args)
            both.wait()
            return row
        threads = [threading.Thread(target=join, args=(i, p))
                   for i, p in enumerate((self.bruno, self.carla))]
        with mock.patch("studies.registry._valid", side_effect=found):
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        # The second waits for the first to finish, and then finds the invitation used.
        self.assertEqual(sorted(a.status_code for a in answers), [201, 404],
                         [a.text for a in answers])
        with self.database.session() as session:
            self.assertEqual(session.query(db.JoinRequest).count(), 1)

    def test_only_the_first_of_two_things_at_once_happens_to_an_invitation(self):
        other = TestClient(members_app(self.settings, self.database))
        close = registry._close

        def use(client, path, _number, secret, request):
            return client.post(f"{path}/join-requests", json={"join_request": request, "secret": secret},
                               headers=self.bruno.headers)

        def decline(client, path, _number, secret, _request):
            return client.post(f"{path}/invitations/decline", json={"secret": secret},
                               headers=self.carla.headers)

        def cancel(client, path, number, _secret, _request):
            return client.delete(f"{path}/invitations/{number}", headers=self.ana.headers)

        for number, (late, first, status, state) in enumerate((
            (use, cancel, 404, "canceled"), (use, decline, 404, "declined"),
            (use, use, 201, "used"), (cancel, use, 409, "used"), (decline, use, 404, "used"),
            (cancel, decline, 204, "declined"),
        ), 1):
            with self.subTest(late=late.__name__, first=first.__name__):
                study_id = self.call(self.ana, "POST", "/studies", self.draft(goal=f"Study {number}"),
                                     201).json()["study_id"]
                case = (f"{API}/studies/{study_id}", number, self.invite(study_id),
                        self.join_request(self.bruno, study_id))
                before = [lambda: first(other, *case)]

                def closing(*args, **values):
                    # The late one has found the invitation open: now the first one happens.
                    if before:
                        thread = threading.Thread(target=before.pop())
                        thread.start()
                        thread.join()
                    return close(*args, **values)
                with mock.patch("studies.registry._close", side_effect=closing):
                    answer = late(self.members, *case)
                self.assertEqual(answer.status_code, status, answer.text)
                row = self.call(self.ana, "GET", f"/studies/{study_id}/invitations",
                                status=200).json()[0]
                self.assertEqual((row["state"], row["email"] is None), (state, state != "used"))
                requests_ = self.call(self.ana, "GET", f"/studies/{study_id}/join-requests",
                                      status=200).json()
                self.assertEqual([r["digest"] for r in requests_],
                                 [row["join_request"]] if state == "used" else [])

    def test_an_invitation_used_already_is_not_cancelled(self):
        study_id = self.create()
        _, digest = self.join(self.bruno, study_id, accept=False)
        path = f"/studies/{study_id}/invitations"
        self.assertIn("used already", self.call(self.ana, "DELETE", f"{path}/1", status=409).text)
        row = self.call(self.ana, "GET", path, status=200).json()[0]
        self.assertEqual((row["state"], row["email"], row["join_request"]),
                         ("used", "bruno@example.org", digest))

    def test_new_keys_need_no_new_invitation(self):
        study_id = self.create()
        joins = f"/studies/{study_id}/join-requests"
        self.join(self.bruno, study_id, accept=False)
        for accepted in (False, True):
            if accepted:
                digest = self.call(self.ana, "GET", joins, status=200).json()[0]["digest"]
                self.call(self.ana, "POST", f"{joins}/{digest}/accept", status=204)
            self.bruno = Person(self.issuer, "bruno")
            self.call(self.bruno, "POST", joins,
                      {"join_request": self.join_request(self.bruno, study_id)}, 201)
            listed = self.call(self.ana, "GET", joins, status=200).json()
            self.assertEqual([r["accepted"] for r in listed], [False])
            self.assertEqual(listed[0]["join_request"]["signing_key"], self.bruno.jwk)
            # The invitation goes with him: until he is accepted, Ana sees his address by it.
            row = self.call(self.ana, "GET", f"/studies/{study_id}/invitations", status=200).json()[0]
            self.assertEqual((row["join_request"], row["email"]),
                             (listed[0]["digest"], None if accepted else "bruno@example.org"))
        self.assertIn("another role needs an invitation", self.call(
            self.bruno, "POST", joins, {"join_request": self.join_request(
                self.bruno, study_id, "receives_results")}, 409).text)
        # A secret sent with new keys is checked and used up all the same.
        secret = self.invite(study_id)
        self.bruno = Person(self.issuer, "bruno")
        self.call(self.bruno, "POST", joins, {"join_request": self.join_request(self.bruno, study_id),
                                              "secret": "y" * 43}, 404)
        self.call(self.bruno, "POST", joins, {"join_request": self.join_request(self.bruno, study_id),
                                              "secret": secret}, 201)
        self.assertEqual(self.call(self.ana, "GET", f"/studies/{study_id}/invitations",
                                   status=200).json()[-1]["state"], "used")

    def test_a_mail_server_that_never_answers_holds_nobody_up(self):
        self.with_mail(hangs=True)
        study_id = self.create()
        answer = {}

        def invite():
            started = time.monotonic()
            answer["made"] = self.call(self.ana, "POST", f"/studies/{study_id}/invitations",
                                       {"email": "bruno@example.org", "role": "runs_jobs"}, 201)
            answer["took"] = time.monotonic() - started
        thread = threading.Thread(target=invite)
        thread.start()
        time.sleep(1)
        started = time.monotonic()
        self.call(self.carla, "POST", "/studies", self.draft(self.carla), 201)
        self.assertLess(time.monotonic() - started, 2)
        thread.join()
        self.assertLess(answer["took"], 10)
        self.assertFalse(answer["made"].json()["emailed"])
        self.assertEqual(self.call(self.ana, "GET", f"/studies/{study_id}/invitations",
                                   status=200).json()[0]["state"], "not_sent")

    def test_a_slow_mail_server_is_given_up_on_in_all(self):
        # Each answer comes within the time of one step, and all of them do not.
        connect = mail._connect
        for slow, connecting in ((0.3, 0), ({"MAIL": 0.9, "RCPT": 30}, 0), (0, 1.5)):
            with self.subTest(slow=slow, connecting=connecting):
                server = self.with_mail(slow=slow)

                def connected(settings):
                    time.sleep(connecting)
                    return connect(settings)
                study_id = self.create()
                with (mock.patch("studies.mail.DEADLINE_S", 1),
                      mock.patch("studies.mail._connect", side_effect=connected)):
                    started = time.monotonic()
                    made = self.call(self.ana, "POST", f"/studies/{study_id}/invitations",
                                     {"email": "bruno@example.org", "role": "runs_jobs"}, 201).json()
                    self.assertLess(time.monotonic() - started, 1.7)
                self.assertFalse(made["emailed"])
                # Nor does it go out later, once the answer said it did not.
                time.sleep(1.2)
                self.assertEqual(server.mails, [])

    def test_an_email_the_server_took_was_sent_however_it_says_goodbye(self):
        self.with_mail(slow={"QUIT": 30})
        study_id = self.create()
        started = time.monotonic()
        made = self.call(self.ana, "POST", f"/studies/{study_id}/invitations",
                         {"email": "bruno@example.org", "role": "runs_jobs"}, 201).json()
        self.assertLess(time.monotonic() - started, 2)
        self.assertTrue(made["emailed"])

    def test_the_log_says_an_invitation_was_emailed_only_if_it_was(self):
        server = self.with_mail()
        study_id = self.create()
        with self.assertLogs("studies.mail", logging.INFO) as logs:
            self.invite(study_id)
        self.assertIn("Invitation emailed", logs.output[0])
        server.close()
        with self.assertLogs("studies.mail", logging.INFO) as logs:
            self.invite(study_id)
        self.assertEqual(len(logs.output), 1)
        self.assertIn("did not take an invitation", logs.output[0])

    def test_names_cannot_add_recipients_or_headers(self):
        server = self.with_mail()
        self.assertIn("one line", self.call(self.ana, "POST", "/studies", self.draft(
            name="Allele\r\nBcc: mallory@example.org"), 422).text)
        draft = self.draft(goal="Counts\r\nBcc: mallory@example.org",
                           proposer=self.named_keys(self.ana, "Ana\r\nBcc: mallory@example.org\u202e"))
        study_id = self.call(self.ana, "POST", "/studies", draft, 201).json()["study_id"]
        self.call(self.ana, "POST", f"/studies/{study_id}/invitations",
                  {"email": "bruno@example.org", "role": "runs_jobs"}, 201)
        self.assertEqual(server.recipients, ["<bruno@example.org>"])
        email = server.mails[0]
        self.assertIsNone(email["Bcc"])
        self.assertEqual(email["Subject"],
                         'Ana Bcc: mallory@example.org invites you to the study '
                         '"Counts Bcc: mallory@example.org"')
        self.assertNotIn("\nBcc:", email.get_content())

    def test_the_secret_is_kept_neither_in_the_logs_nor_the_database(self):
        self.with_mail()
        study_id = self.create()
        path = f"/studies/{study_id}"
        with self.assertLogs(level=logging.DEBUG) as logs:
            logging.getLogger("studies").info("logs are read")
            secret = self.invite(study_id)
            self.call(self.bruno, "POST", f"{path}/invitations/open", {"secret": secret}, 200)
            self.call(self.bruno, "POST", f"{path}/join-requests",
                      {"join_request": self.join_request(self.bruno, study_id), "secret": secret}, 201)
            declined = self.invite(study_id)
            self.call(self.carla, "POST", f"{path}/invitations/decline", {"secret": declined}, 204)
        for text_ in (secret, declined):
            self.assertNotIn(text_, "\n".join(logs.output))
        with self.database.engine.connect() as connection:
            for table in db.Base.metadata.sorted_tables:
                for row in connection.execute(table.select()):
                    for value in row:
                        held = value if isinstance(value, bytes) else str(value).encode()
                        for text_ in (secret, declined):
                            self.assertNotIn(text_.encode(), held, table.name)

    def test_the_address_goes_once_it_is_not_needed(self):
        study_id = self.create()
        path = f"/studies/{study_id}"

        def addresses():
            return [row["email"] for row in self.call(self.ana, "GET", f"{path}/invitations",
                                                      status=200).json()]
        _, confirmed = self.join(self.bruno, study_id, accept=False)
        _, refused = self.join(self.carla, study_id, accept=False)
        declined, _, _ = (self.invite(study_id, email=f"{n}@example.org") for n in ("d", "c", "e"))
        self.assertEqual(addresses(), ["bruno@example.org", "carla@example.org", "d@example.org",
                                       "c@example.org", "e@example.org"])
        self.call(self.ana, "POST", f"{path}/join-requests/{confirmed}/accept", status=204)
        self.call(self.ana, "POST", f"{path}/join-requests/{refused}/refuse", status=204)
        self.call(self.mallory, "POST", f"{path}/invitations/decline", {"secret": declined}, 204)
        self.call(self.ana, "DELETE", f"{path}/invitations/4", status=204)
        self.assertEqual(addresses(), [None, None, None, None, "e@example.org"])
        later = datetime.now(timezone.utc) + timedelta(days=7, minutes=1)
        with self.database.session() as session:
            registry.expire(session, later)
        self.assertEqual(addresses(), [None] * 5)
        with mock.patch("studies.app.now", return_value=later):
            self.assertEqual([row["state"] for row in self.call(
                self.ana, "GET", f"{path}/invitations", status=200).json()],
                ["used", "used", "declined", "canceled", "expired"])

    def test_waiting_invitations_need_a_verified_email(self):
        study_id = self.create()
        self.invite(study_id, email="bruno@example.org")
        self.assertEqual(self.waiting(self.bruno), [])
        self.assertEqual(self.waiting(self.bruno, email="bruno@example.org", email_verified=False), [])
        self.assertEqual(self.waiting(self.mallory, email="mallory@example.org"), [])
        self.assertEqual(len(self.waiting(self.bruno, email="Bruno@EXAMPLE.org",
                                          email_verified=True)), 1)

    def test_how_many_invitations(self):
        studies = [self.create()] + [self.call(self.ana, "POST", "/studies", self.draft(
            goal=f"Count reads {n}"), 201).json()["study_id"] for n in (2, 3)]
        for n in range(registry.MAX_OPEN_PER_STUDY):
            self.invite(studies[0], email=f"p{n}@example.org")
        body = {"email": "one-more@example.org", "role": "runs_jobs"}
        self.assertIn("not used yet", self.call(self.ana, "POST", f"/studies/{studies[0]}/invitations",
                                                body, 429).text)
        self.call(self.ana, "DELETE", f"/studies/{studies[0]}/invitations/1", status=204)
        self.invite(studies[0], email="again@example.org")
        for n in range(registry.MAX_PER_PERSON_A_DAY - registry.MAX_OPEN_PER_STUDY - 1):
            self.invite(studies[1], email=f"q{n}@example.org")
        self.assertIn("24 hours", self.call(self.ana, "POST", f"/studies/{studies[2]}/invitations",
                                            body, 429).text)

    # The migration

    def test_the_migration_keeps_every_workflow_asked(self):
        self.members.close()
        self.internal.close()
        self.database.engine.dispose()
        url = os.environ.get("STUDIES_TEST_DATABASE_URL")
        if url:
            engine = create_engine(url)
            with engine.begin() as connection:
                connection.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public"))
            engine.dispose()
        else:
            url = f"sqlite:///{self.folder}/made-with-0001.db"
        config = Config()
        config.set_main_option("script_location", str(MIGRATIONS))
        config.attributes["url"] = url
        command.upgrade(config, "0001")

        draft = self.draft()
        study_id = documents.study_id_of(draft)
        v1 = self.version(study_id, members=[{"member": "m-01", **draft["proposer"]}])
        added = datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc)
        engine = create_engine(url)
        tables = MetaData()
        table = lambda name: Table(name, tables, autoload_with=engine)  # noqa: E731
        with engine.begin() as connection:
            connection.execute(insert(table("studies")).values(
                study_id=study_id, draft=documents.canonical(draft), proposer=f"{self.issuer.url}#ana",
                goal="Count reads", open_to_join=True, created_at=added,
                ends_at=datetime(2030, 1, 1, tzinfo=timezone.utc),
                delete_after=datetime(2030, 2, 1, tzinfo=timezone.utc)))
            connection.execute(insert(table("versions")).values(
                study_id=study_id, version=1, digest=documents.version_digest(v1),
                document=documents.canonical(v1), stored_at=added))
            for node in ("silo-a", "silo-b"):
                connection.execute(insert(table("version_nodes")).values(
                    study_id=study_id, version=1, node=node))
            connection.execute(insert(table("workflows")).values(
                study_id=study_id, study_version=1, digest=documents.digest(self.WORKFLOW),
                document=documents.canonical(self.WORKFLOW), added_by=f"{self.issuer.url}#ana",
                withdrawn=False, stored_at=added))
        engine.dispose()
        migrate(self.settings.model_copy(update={"database_url": url}))

        self.database = db.Database(db.make_engine(url))
        self.addCleanup(self.database.engine.dispose)
        self.members = TestClient(members_app(self.settings, self.database))
        self.internal = TestClient(internal_app(self.settings, self.database, self.sites))
        digest = documents.digest(self.WORKFLOW)
        self.assertIn(("workflow", digest), self.pending())
        workflow = self.call(self.ana, "GET", f"/studies/{study_id}", status=200).json()["workflows"][0]
        self.assertEqual((workflow["added_by"], workflow["about"]), ("m-01", None))
        self.assertEqual(datetime.fromisoformat(workflow["asked_at"]), added)
        self.assertEqual(workflow["added_at"], workflow["asked_at"])

    # A new version of a study that has workflows

    def second_version(self, study_id, digest, status=201, **changes):
        body = self.version(study_id, 2, digest, **changes)
        return self.call(self.ana, "POST", f"/studies/{study_id}/versions", body, status)

    def workflows_of(self, study_id):
        view = self.call(self.ana, "GET", f"/studies/{study_id}", status=200).json()
        return {(w["study_version"], w["digest"]): w for w in view["workflows"]}

    def test_a_new_version_keeps_the_workflows_and_each_is_decided_again(self):
        study_id, _, digest = self.study()
        about = {"name": "Count reads", "canvas": {"nodes": []}}
        kept = self.add(self.bruno, study_id, about=about).json()["digest"]
        gone = self.add(self.bruno, study_id, workflow={**self.WORKFLOW, "edges": []}).json()["digest"]
        self.call(self.bruno, "POST", f"/studies/{study_id}/workflows/{gone}/withdraw", status=204)
        for decision in (self.a.decide(1, digest), self.a.decide(2, kept, study=digest)):
            self.assertEqual(self.internal.post(INTERNAL + "/decisions", json=decision).status_code, 204)
        digest2 = self.second_version(study_id, digest).json()["digest"]

        found = self.workflows_of(study_id)
        self.assertEqual(set(found), {(1, kept), (1, gone), (2, kept)})
        first, second = found[(1, kept)], found[(2, kept)]
        self.assertEqual((second["about"], second["added_by"], second["added_at"]),
                         (about, "m-02", first["added_at"]))
        # What a node decided in version 1 holds there only.
        self.assertIsNotNone(first["asked_at"])
        self.assertIsNone(second["asked_at"])
        self.assertEqual([[n["state"] for n in w["nodes"]] for w in (first, second)],
                         [["approved", "pending"], ["pending", "pending"]])
        # No node gets it in version 2 until a member asks.
        self.assertEqual(self.pending(), [("study", digest2)])
        self.call(self.ana, "POST", f"/studies/{study_id}/workflows/{kept}/ask", status=204)
        self.assertEqual(self.pending(), [("study", digest2), ("workflow", kept)])
        self.assertEqual([p["version"] for p in self.internal.get(INTERNAL + "/nodes/silo-a/pending")
                          .json()["pending_approvals"]], [2, 2])
        for decision in (self.a.decide(3, digest2), self.a.decide(4, kept, study=digest2, action="refuse")):
            self.assertEqual(self.internal.post(INTERNAL + "/decisions", json=decision).status_code, 204)
        self.assertEqual(self.pending(), [])
        found = self.workflows_of(study_id)
        self.assertEqual([found[(v, kept)]["nodes"][0]["state"] for v in (1, 2)], ["approved", "refused"])
        self.assertEqual([len(found[(v, kept)]["nodes"][0]["decisions"]) for v in (1, 2)], [1, 1])

    def test_a_workflow_goes_only_to_the_latest_version(self):
        study_id, _, digest = self.study()
        self.second_version(study_id, digest)
        self.assertIn("the latest version is 2", self.add(self.bruno, study_id, 409).text)
        path = f"/studies/{study_id}/workflows"
        self.call(self.bruno, "POST", path, {"study_version": 3, "workflow": self.WORKFLOW}, 404)
        self.call(self.bruno, "POST", path, {"study_version": 2, "workflow": self.WORKFLOW}, 201)

    def test_a_workflow_is_withdrawn_from_every_version(self):
        study_id, _, digest = self.study()
        workflow = self.add(self.bruno, study_id).json()["digest"]
        digest2 = self.second_version(study_id, digest).json()["digest"]
        self.call(self.bruno, "POST", f"/studies/{study_id}/workflows/{workflow}/withdraw", status=204)
        self.assertEqual([w["withdrawn"] for w in self.workflows_of(study_id).values()], [True, True])
        # silo-b still has version 1 before it, and is not shown the workflow there either.
        self.assertEqual(self.pending("silo-b"), [("study", digest), ("study", digest2)])
        # The next version starts without it, so it can be shared again.
        body = self.version(study_id, 3, digest2)
        self.call(self.ana, "POST", f"/studies/{study_id}/versions", body, 201)
        self.assertNotIn((3, workflow), self.workflows_of(study_id))
        self.call(self.ana, "POST", f"/studies/{study_id}/workflows",
                  {"study_version": 3, "workflow": self.WORKFLOW}, 201)
        self.assertEqual(self.workflows_of(study_id)[(3, workflow)]["added_by"], "m-01")

    def test_a_node_past_a_version_is_not_shown_its_workflows(self):
        study_id, _, digest = self.study()
        self.add(self.bruno, study_id)
        digest2 = self.second_version(study_id, digest).json()["digest"]
        self.assertEqual([kind for kind, _ in self.pending()], ["study", "study", "workflow"])
        self.internal.post(INTERNAL + "/decisions", json=self.a.decide(1, digest2))
        self.assertEqual(self.pending(), [])

    def test_who_is_left_out_of_a_new_version_leaves_with_it(self):
        study_id, _, digest = self.study()
        requests_ = f"/studies/{study_id}/join-requests"
        workflow = self.add(self.bruno, study_id).json()["digest"]
        self.join(self.mallory, study_id)
        listed = {r["join_request"]["ls_aai_id"]: r for r in
                  self.call(self.ana, "GET", requests_, status=200).json()}
        node = f"{INTERNAL}/nodes/silo-b/studies/{study_id}/versions/1/joining"
        joining = self.internal.get(node).json()
        # A version names him, so nodes still need his request: it is not refused.
        self.assertIn("a new version without them takes them out", self.call(
            self.ana, "POST", f"{requests_}/{listed['bruno']['digest']}/refuse", status=409).text)
        self.second_version(study_id, digest, members=[
            {"member": "m-01", **self.joined[self.ana]},
            {"member": "m-03", "result_key": self.carla.result_key}])

        left = {r["join_request"]["ls_aai_id"]: r["left_at"] for r in
                self.call(self.ana, "GET", requests_, status=200).json()}
        self.assertIsNotNone(left["bruno"])
        # Who stays, and who was accepted since version 1 and waits for the next, do not.
        self.assertEqual((left["carla"], left["mallory"]), (None, None))
        self.call(self.bruno, "GET", f"/studies/{study_id}", status=404)
        self.assertNotIn(study_id, [s["study_id"] for s in self.listed(self.bruno)])
        self.call(self.mallory, "GET", f"/studies/{study_id}", status=200)
        self.assertEqual(self.internal.get(node).json(), joining)
        self.assertEqual(self.workflows_of(study_id)[(2, workflow)]["added_by"], None)
        # One no version lists yet is refused as before.
        self.call(self.ana, "POST", f"{requests_}/{listed['mallory']['digest']}/refuse", status=204)
        self.assertNotIn("mallory", [r["join_request"]["ls_aai_id"] for r in
                                     self.call(self.ana, "GET", requests_, status=200).json()])

    def test_who_made_new_keys_and_is_left_out_of_a_new_version_leaves_too(self):
        study_id, _, digest = self.study()
        requests_ = f"/studies/{study_id}/join-requests"
        self.bruno = Person(self.issuer, "bruno")
        again = self.call(self.bruno, "POST", requests_,
                          {"join_request": self.join_request(self.bruno, study_id)}, 201).json()["digest"]
        self.call(self.ana, "POST", f"{requests_}/{again}/accept", status=204)
        self.call(self.bruno, "GET", f"/studies/{study_id}", status=200)
        digest2 = self.second_version(study_id, digest, members=[
            {"member": "m-01", **self.joined[self.ana]},
            {"member": "m-03", "result_key": self.carla.result_key}]).json()["digest"]

        def left():
            return {r["join_request"]["ls_aai_id"]: r["left_at"] is not None for r in
                    self.call(self.ana, "GET", requests_, status=200).json()}
        self.assertEqual(left(), {"bruno": True, "carla": False})
        self.call(self.bruno, "GET", f"/studies/{study_id}", status=404)
        self.assertNotIn(study_id, [s["study_id"] for s in self.listed(self.bruno)])
        # Who only gets results leaves the same way.
        self.call(self.ana, "POST", f"/studies/{study_id}/versions", self.version(
            study_id, 3, digest2, members=[{"member": "m-01", **self.joined[self.ana]}]), 201)
        self.assertEqual(left(), {"bruno": True, "carla": True})

    def test_a_workflow_added_while_the_study_ends_sees_the_end(self):
        study_id, _, _ = self.study()
        end = self.end(study_id, datetime.now(timezone.utc) - timedelta(seconds=2))
        held = registry._locked

        def locked(session, study):
            # The study ends just before the workflow gets to hold it.
            with mock.patch("studies.registry._locked", held):
                self.send_end(study_id, end, 204)
            return held(session, study)
        with mock.patch("studies.registry._locked", side_effect=locked):
            self.assertIn("the study has ended", self.add(self.bruno, study_id, 409).text)
        self.assertEqual(self.workflows_of(study_id), {})

    def test_refusing_someone_while_a_version_that_lists_them_is_stored(self):
        if not os.environ.get("STUDIES_TEST_DATABASE_URL"):
            self.skipTest("SQLite has no rows to lock: this needs Postgres")
        study_id, _, digest = self.study()
        request, joined = self.join(self.mallory, study_id)
        v2 = self.version(study_id, 2, digest, members=[
            {"member": "m-01", **self.joined[self.ana]}, {"member": "m-02", **self.joined[self.bruno]},
            {"member": "m-03", "result_key": self.carla.result_key},
            {"member": "m-04", **{k: request[k] for k in
                                  ("ls_aai_id", "signing_key", "result_key", "binding_token")}}])
        clients = [TestClient(members_app(self.settings, self.database)) for _ in range(2)]
        answers = {}
        # The version has read who is accepted, and holds on until the refusal had its chance.
        refused = threading.Event()
        carry, gone = registry._carry_workflows, registry._of_request

        def carried(*args):
            refused.wait(timeout=2)
            return carry(*args)

        def deleted(*args, **kwargs):
            refused.set()
            return gone(*args, **kwargs)

        def send(name, index, path, body):
            answers[name] = clients[index].post(API + path, json=body, headers=self.ana.headers)
        threads = [threading.Thread(target=send, args=args) for args in (
            ("version", 0, f"/studies/{study_id}/versions", v2),
            ("refuse", 1, f"/studies/{study_id}/join-requests/{joined}/refuse", None))]
        with mock.patch("studies.registry._carry_workflows", side_effect=carried), \
                mock.patch("studies.registry._of_request", side_effect=deleted):
            threads[0].start()
            time.sleep(0.5)
            threads[1].start()
            for thread in threads:
                thread.join()
        self.assertEqual((answers["version"].status_code, answers["refuse"].status_code), (201, 409),
                         [answers[name].text for name in ("version", "refuse")])
        self.assertIn(joined, [r["digest"] for r in self.call(
            self.ana, "GET", f"/studies/{study_id}/join-requests", status=200).json()])

    def test_two_versions_at_once_and_a_workflow_with_them(self):
        if not os.environ.get("STUDIES_TEST_DATABASE_URL"):
            self.skipTest("SQLite has no rows to lock: this needs Postgres")
        study_id, _, digest = self.study()
        ready = threading.Barrier(3)
        answers = {}

        def send(name, person, path, body):
            headers = person.headers
            ready.wait()
            answers[name] = self.members.post(API + path, json=body, headers=headers)
        versions = f"/studies/{study_id}/versions"
        threads = [threading.Thread(target=send, args=args) for args in (
            ("two", self.ana, versions, self.version(study_id, 2, digest)),
            ("other two", self.ana, versions, self.version(study_id, 2, digest, goal="Other")),
            ("workflow", self.bruno, f"/studies/{study_id}/workflows",
             {"study_version": 1, "workflow": self.WORKFLOW}))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sorted(answers[name].status_code for name in ("two", "other two")), [201, 409])
        # The workflow came first, and version 2 has it, or it is told of version 2.
        kept = answers["workflow"].status_code
        self.assertIn(kept, (201, 409), answers["workflow"].text)
        self.assertEqual([v for v, _ in self.workflows_of(study_id)], [1, 2] if kept == 201 else [])

    def test_the_migration_says_which_version_each_decision_is_for(self):
        self.members.close()
        self.internal.close()
        self.database.engine.dispose()
        url = os.environ.get("STUDIES_TEST_DATABASE_URL")
        if url:
            engine = create_engine(url)
            with engine.begin() as connection:
                connection.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public"))
            engine.dispose()
        else:
            url = f"sqlite:///{self.folder}/made-with-0004.db"
        config = Config()
        config.set_main_option("script_location", str(MIGRATIONS))
        config.attributes["url"] = url
        command.upgrade(config, "0004")

        draft = self.draft()
        study_id = documents.study_id_of(draft)
        members = [{"member": "m-01", **draft["proposer"]}]
        v1 = self.version(study_id, members=members)
        v2 = self.version(study_id, 2, documents.version_digest(v1), members=members)
        digests = [documents.version_digest(v) for v in (v1, v2)]
        workflow = documents.digest(self.WORKFLOW)
        added = datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc)
        engine = create_engine(url)
        tables = MetaData()
        table = lambda name: Table(name, tables, autoload_with=engine)  # noqa: E731
        with engine.begin() as connection:
            connection.execute(insert(table("studies")).values(
                study_id=study_id, draft=documents.canonical(draft), proposer=f"{self.issuer.url}#ana",
                goal="Count reads", created_at=added, ends_at=datetime(2030, 1, 1, tzinfo=timezone.utc),
                delete_after=datetime(2030, 2, 1, tzinfo=timezone.utc)))
            for number, document in enumerate((v1, v2), 1):
                connection.execute(insert(table("versions")).values(
                    study_id=study_id, version=number, digest=documents.version_digest(document),
                    document=documents.canonical(document), stored_at=added))
                for node in ("silo-a", "silo-b"):
                    connection.execute(insert(table("version_nodes")).values(
                        study_id=study_id, version=number, node=node))
            connection.execute(insert(table("workflows")).values(
                study_id=study_id, study_version=1, digest=workflow, asked_at=added,
                document=documents.canonical(self.WORKFLOW), added_by=f"{self.issuer.url}#ana",
                withdrawn=False, stored_at=added))
            for approval in (self.a.decide(1, digests[0]), self.a.decide(2, digests[1]),
                             self.a.decide(3, workflow, study=digests[0])):
                decision = approval["decision"]
                connection.execute(insert(table("decisions")).values(
                    node="silo-a", decision_id=approval["decision_id"], study_id=study_id,
                    subject_type=decision["subject_type"], subject_hash=decision["subject_hash"],
                    action="approve", document=documents.canonical(decision),
                    signature=approval["signature"], at=added, stored_at=added))
        engine.dispose()

        def versions():
            engine = create_engine(url)
            with engine.connect() as connection:
                rows = connection.execute(text(
                    "SELECT decision_id, study_version FROM decisions ORDER BY decision_id")).all()
            engine.dispose()
            return [tuple(row) for row in rows]
        command.upgrade(config, "0005")
        self.assertEqual(versions(), [(1, 1), (2, 2), (3, 1)])
        # The same workflow fits in version 2 now, and the way back keeps only that one.
        engine = create_engine(url)
        with engine.begin() as connection:
            workflows = Table("workflows", MetaData(), autoload_with=engine)
            connection.execute(insert(workflows).values(
                study_id=study_id, study_version=2, digest=workflow, asked_at=added,
                document=documents.canonical(self.WORKFLOW), added_by=f"{self.issuer.url}#ana",
                withdrawn=False, stored_at=added))
        engine.dispose()
        command.downgrade(config, "0004")
        engine = create_engine(url)
        with engine.connect() as connection:
            self.assertEqual(connection.execute(text(
                "SELECT study_version FROM workflows")).all(), [(2,)])
            self.assertEqual(connection.execute(text(
                "SELECT decision_id FROM decisions ORDER BY decision_id")).all(), [(1,), (2,)])
        engine.dispose()
        command.upgrade(config, "head")
        self.assertEqual(versions(), [(1, 1), (2, 2)])

    def test_the_tables_are_the_ones_the_code_says(self):
        with self.database.engine.connect() as connection:
            found = compare_metadata(MigrationContext.configure(connection), db.Base.metadata)
        self.assertEqual(found, [])

    # Ending a study before its date, and leaving it

    def end(self, study_id, ends_at, version=1, person=None, **changes):
        stamp = ends_at.replace(microsecond=0).isoformat().replace("+00:00", "Z")
        return (person or self.ana).sign({"schema": documents.STUDY_END_SCHEMA,
                                          "study_id": study_id, "version": version,
                                          "ends_at": stamp, "at": stamp, **changes})

    def send_end(self, study_id, document, status, person=None):
        return self.call(person or self.ana, "POST", f"/studies/{study_id}/end", document, status)

    def ends_at(self, person, study_id):
        listed = {s["study_id"]: s for s in self.listed(person)}
        return datetime.fromisoformat(listed[study_id]["ends_at"])

    def test_ending_now_in_a_week_and_then_in_three_days(self):
        study_id, _, _ = self.study()
        now = datetime.now(timezone.utc).replace(microsecond=0)
        week, three_days = self.end(study_id, now + timedelta(days=7)), self.end(
            study_id, now + timedelta(days=3))
        self.invite(study_id)
        self.send_end(study_id, week, 204)
        self.assertEqual(self.ends_at(self.bruno, study_id), now + timedelta(days=7))
        self.assertEqual(self.call(self.bruno, "GET", f"/studies/{study_id}", status=200)
                         .json()["end"], week)
        # A later end still lets the invitations be used until then.
        self.assertEqual([i["state"] for i in self.call(
            self.ana, "GET", f"/studies/{study_id}/invitations", status=200).json()
            if i["used_at"] is None], ["not_sent"])
        self.send_end(study_id, three_days, 204)
        self.assertEqual(self.ends_at(self.ana, study_id), now + timedelta(days=3))
        self.assertIn("ends earlier already", self.send_end(study_id, week, 409).text)
        with self.database.session() as session:
            study = session.get(db.Study, study_id)
            self.assertEqual(db.utc(study.delete_after), now + timedelta(days=3 + 30))

        self.send_end(study_id, self.end(study_id, now), 204)
        invitations = self.call(self.ana, "GET", f"/studies/{study_id}/invitations",
                                status=200).json()
        self.assertEqual([(i["state"], i["email"]) for i in invitations if i["used_at"] is None],
                         [("canceled", None)])

    def test_each_check_on_an_end(self):
        study_id, v1, digest = self.study()
        now = datetime.now(timezone.utc)
        good = self.end(study_id, now + timedelta(days=1))
        other = self.create_from(self.draft(goal="Another study"))
        for person, document, status, message in (
            (self.bruno, good, 403, "only the proposer ends the study"),
            (self.mallory, good, 403, "only the proposer ends the study"),
            (self.ana, {**good, "extra": 1}, 422, "Extra inputs"),
            (self.ana, self.end(study_id, now + timedelta(days=1), version=0), 422, "version"),
            (self.ana, self.end(other, now + timedelta(days=1)), 422, "another study"),
            (self.ana, self.end(study_id, now + timedelta(days=1), person=self.bruno), 422,
             "not signed with the proposer's"),
            (self.ana, self.end(study_id, datetime(2030, 1, 2, tzinfo=timezone.utc)), 422,
             "a later end is a new version of the study"),
            (self.ana, self.end(study_id, now - timedelta(minutes=10)), 422,
             "more than five minutes"),
        ):
            with self.subTest(message):
                self.assertIn(message, self.send_end(study_id, document, status, person).text)
        empty = self.create_from(self.draft(goal="Count more reads"))
        self.assertIn("has no version yet",
                      self.send_end(empty, self.end(empty, now + timedelta(days=1)), 409).text)
        self.send_end(study_id, good, 204)
        self.send_end(study_id, good, 204)
        # Four minutes late is still now: the clocks of two machines may differ.
        late = self.end(study_id, now - timedelta(minutes=4))
        self.send_end(study_id, late, 204)
        self.send_end(study_id, late, 204)
        self.assertIn("the study has ended",
                      self.send_end(study_id, self.end(study_id, now - timedelta(minutes=1)),
                                    409).text)
        v2 = self.version(study_id, 2, digest)
        self.call(self.ana, "POST", f"/studies/{study_id}/versions", v2, 201)
        for version in (1, 3):
            with self.subTest(version=version):
                self.assertIn("the latest version is 2", self.send_end(
                    study_id, self.end(study_id, now + timedelta(days=1), version=version),
                    409).text)
        self.assertIsNone(self.call(self.ana, "GET", f"/studies/{study_id}", status=200)
                          .json()["end"])

    def create_from(self, draft):
        return self.call(self.ana, "POST", "/studies", draft, 201).json()["study_id"]

    def test_after_the_end_only_a_new_version_takes_anything(self):
        study_id, _, digest = self.study()
        workflow = self.add(self.bruno, study_id, ask=False).json()["digest"]
        end = self.end(study_id, datetime.now(timezone.utc))
        self.send_end(study_id, end, 204)
        path = f"/studies/{study_id}"
        for person, method, route, body in (
            (self.bruno, "POST", "/workflows", {"study_version": 1, "workflow": {
                **self.WORKFLOW, "edges": []}}),
            (self.bruno, "POST", f"/workflows/{workflow}/ask", None),
            (self.bruno, "POST", "/versions/1/acceptances",
             self.acceptance(self.bruno, "m-02", study_id, 1, digest)),
            (self.ana, "POST", "/invitations", {"email": "dora@example.org", "role": "runs_jobs"}),
        ):
            with self.subTest(route):
                self.assertIn("the study has ended",
                              self.call(person, method, path + route, body, 409).text)
        v2 = self.version(study_id, 2, digest, ends_at="2031-01-01T00:00:00Z")
        self.call(self.ana, "POST", f"{path}/versions", v2, 201)
        view = self.call(self.bruno, "GET", path, status=200).json()
        self.assertIsNone(view["end"])
        # A node that has not approved version 2 still goes by the end of version 1.
        self.assertEqual([version["end"] for version in view["versions"]], [end, None])
        self.call(self.bruno, "POST", f"{path}/workflows/{workflow}/ask", status=204)
        self.call(self.ana, "POST", f"{path}/invitations",
                  {"email": "dora@example.org", "role": "runs_jobs"}, 201)
        self.call(self.bruno, "POST", f"{path}/versions/2/acceptances",
                  self.acceptance(self.bruno, "m-02", study_id, 2, documents.version_digest(v2)),
                  204)

    def ends(self, node):
        return self.internal.get(f"{INTERNAL}/nodes/{node}/pending").json()["ends"]

    def test_an_end_goes_to_every_node_a_version_names_until_the_last_date(self):
        study_id, v1, digest = self.study()
        only_a = [n for n in v1["nodes"] if n["node"] == "silo-a"]
        self.call(self.ana, "POST", f"/studies/{study_id}/versions", self.version(
            study_id, 2, digest, nodes=only_a, ends_at="2029-01-01T00:00:00Z"), 201)
        # silo-c is only in another study, which goes on.
        other = self.create_from(self.draft(goal="Another study"))
        self.call(self.ana, "POST", f"/studies/{other}/versions", self.version(
            other, members=[{"member": "m-01", **self.joined[self.ana]}],
            nodes=[{**v1["nodes"][0], "node": "silo-c"}]), 201)
        end = self.end(study_id, datetime.now(timezone.utc) + timedelta(days=1), version=2)
        self.send_end(study_id, end, 204)
        # silo-b left in version 2, and still holds version 1 approved: it has to stop too.
        self.assertEqual((self.ends("silo-a"), self.ends("silo-b"), self.ends("silo-c")),
                         ([end], [end], []))
        # Taken again on every poll, as the node takes it well.
        self.assertEqual(self.ends("silo-a"), [end])
        # Version 1 lasts a year longer than version 2, so silo-b needs the end until then.
        with self.database.session() as session:
            for moment, ends in ((datetime(2029, 12, 31, 23, 59, tzinfo=timezone.utc), [end]),
                                 (datetime(2030, 1, 1, 0, 0, 1, tzinfo=timezone.utc), [])):
                with self.subTest(moment):
                    self.assertEqual(registry.pending_for(session, "silo-b", moment)["ends"], ends)

    def test_two_ends_at_once_keep_the_earlier(self):
        if not os.environ.get("STUDIES_TEST_DATABASE_URL"):
            self.skipTest("SQLite has no rows to lock: this needs Postgres")
        study_id, _, _ = self.study()
        now = datetime.now(timezone.utc).replace(microsecond=0)
        ends = [self.end(study_id, now + timedelta(days=days)) for days in (7, 3)]
        clients = [TestClient(members_app(self.settings, self.database)) for _ in range(2)]
        answers = [None, None]
        both = threading.Barrier(2, timeout=5)
        valid = documents.es256_valid

        def checked(*args):
            both.wait()
            return valid(*args)

        def send(index):
            answers[index] = clients[index].post(API + f"/studies/{study_id}/end",
                                                 json=ends[index], headers=self.ana.headers)
        threads = [threading.Thread(target=send, args=(i,)) for i in range(2)]
        with mock.patch("studies.documents.es256_valid", side_effect=checked):
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        self.assertTrue(all(a.status_code in (204, 409) for a in answers),
                        [a.text for a in answers])
        self.assertEqual(self.ends_at(self.ana, study_id), now + timedelta(days=3))
        self.assertEqual(self.call(self.ana, "GET", f"/studies/{study_id}", status=200)
                         .json()["end"], ends[1])

    def test_the_study_end_vector_checks_with_the_proposers_key_only(self):
        end = {"schema": "biochef.study-end.v1",
               "study_id": "sha256:cf60705b38cc6ff3b2be5edc530111985d72658472573986a8c8eba6fefa4e61",
               "version": 1, "ends_at": "2027-01-15T18:00:00Z", "at": "2027-01-15T18:00:00Z",
               "signature": {"alg": "ES256", "sig": "Ak0Hj76Aab2aWmTuAOp7WayD5sNKaApkCUl2OKlM9Esr2zp"
                                                    "c--gbMS2QYwsaQPVldYNqYNrCmCXdluve2emIbQ"}}
        proposer = {"crv": "P-256", "kty": "EC", "x": "TDYkbDdmrN8dVGq-05tmyy1CFLOea4m90BTOCvQXY4U",
                    "y": "8hTUUHdFFadsn3zjZnVv4MhH16nRo6f8GOisdK4ZzO0"}
        member = {"crv": "P-256", "kty": "EC", "x": "iUzxk6_veg35znRAG_lTLd9GmlHMrN1ps_B2wC19XXc",
                  "y": "NpFEO-o1-zz1jc_fNGdcCuGSEKWjiELpwXV1Jtn2V5o"}
        registry.parse(documents.StudyEnd, end)
        self.assertTrue(documents.es256_valid(proposer, end))
        self.assertFalse(documents.es256_valid(member, end))
        self.assertFalse(documents.es256_valid(proposer, {**end, "version": 2}))

    def test_a_member_leaves_and_the_proposer_sees_when(self):
        study_id, _, digest = self.study()
        path = f"/studies/{study_id}"
        workflow = self.add(self.bruno, study_id).json()["digest"]
        node = f"{INTERNAL}/nodes/silo-a/studies/{study_id}/versions/1/joining"
        joining = self.internal.get(node).json()
        self.assertIn("leave the study instead",
                      self.call(self.bruno, "DELETE", f"{path}/join-requests/mine", status=409).text)
        self.assertIn("whoever created the study ends it",
                      self.call(self.ana, "POST", f"{path}/leave", status=409).text)
        self.call(self.mallory, "POST", f"{path}/leave", status=404)
        self.join(self.mallory, study_id, accept=False)
        self.call(self.mallory, "POST", f"{path}/leave", status=404)
        self.call(self.bruno, "POST", f"{path}/leave", status=204)

        requests_ = {r["join_request"]["ls_aai_id"]: r for r in self.call(
            self.ana, "GET", f"{path}/join-requests", status=200).json()}
        self.assertIsNotNone(requests_["bruno"]["left_at"])
        self.assertIsNone(requests_["carla"]["left_at"])
        self.assertNotIn(study_id, [s["study_id"] for s in self.listed(self.bruno)])
        self.assertIsNone(self.call(self.ana, "GET", path, status=200).json()
                          ["workflows"][0]["added_by"])
        for method, route, body in (
            ("GET", "", None), ("GET", "/draft", None), ("GET", "/join-requests", None),
            ("DELETE", "/join-requests/mine", None), ("POST", "/leave", None),
            ("POST", "/versions/1/acceptances",
             self.acceptance(self.bruno, "m-02", study_id, 1, digest)),
            ("POST", "/workflows", {"study_version": 1, "workflow": self.WORKFLOW}),
            ("POST", f"/workflows/{workflow}/ask", None),
            ("POST", f"/workflows/{workflow}/withdraw", None),
        ):
            with self.subTest(route or "/", method=method):
                self.call(self.bruno, method, path + route, body, 404)
        # The proposer's own routes answer him as anyone else not in the study.
        dora = Person(self.issuer, "dora")
        for method, route, body in (
            ("GET", "/invitations", None),
            ("POST", "/invitations", {"email": "dora@example.org", "role": "runs_jobs"}),
            ("POST", "/versions", self.version(study_id, 2, digest)),
            ("POST", "/end", self.end(study_id, datetime.now(timezone.utc))),
        ):
            with self.subTest(route, method=method):
                self.assertEqual(self.call(self.bruno, method, path + route, body).status_code,
                                 self.call(dora, method, path + route, body).status_code)
        for decision in ("accept", "refuse"):
            self.call(self.ana, "POST",
                      f"{path}/join-requests/{requests_['bruno']['digest']}/{decision}",
                      status=404)
        self.assertEqual(self.internal.get(node).json(), joining)
        self.assertIn("m-02 has no accepted join request", self.call(
            self.ana, "POST", f"{path}/versions", self.version(study_id, 2, digest), 422).text)
        self.call(self.ana, "POST", f"{path}/versions", self.version(study_id, 2, digest, members=[
            {"member": "m-01", **self.joined[self.ana]},
            {"member": "m-02", "result_key": self.carla.result_key}]), 201)

    def test_who_left_comes_back_with_a_new_invitation_only(self):
        study_id = self.create()
        path = f"/studies/{study_id}/join-requests"
        request = self.join_request(self.bruno, study_id)
        secret = self.invite(study_id, email="bruno@example.org")
        digest = self.call(self.bruno, "POST", path, {"join_request": request, "secret": secret},
                           201).json()["digest"]
        self.call(self.ana, "POST", f"{path}/{digest}/accept", status=204)
        self.call(self.bruno, "POST", f"/studies/{study_id}/leave", status=204)
        for body in ({"join_request": request, "secret": secret}, {"join_request": request}):
            with self.subTest(secret="secret" in body):
                self.assertIn("not valid", self.call(self.bruno, "POST", path, body, 404).text)

        # With the same keys, and with others.
        for person in (self.bruno, Person(self.issuer, "bruno")):
            with self.subTest(same_keys=person is self.bruno):
                again = self.join_request(person, study_id, at="2026-12-19T10:00:00Z")
                digest = self.call(person, "POST", path, {
                    "join_request": again, "secret": self.invite(study_id)}, 201).json()["digest"]
                self.call(self.ana, "POST", f"{path}/{digest}/accept", status=204)
                self.call(person, "GET", f"/studies/{study_id}", status=200)
                self.assertIsNone(self.call(person, "GET", path, status=200).json()[0]["left_at"])
                self.call(person, "POST", f"/studies/{study_id}/leave", status=204)
        # Each invitation stays with the request it was used for.
        used = [i["join_request"] for i in self.call(
            self.ana, "GET", f"/studies/{study_id}/invitations", status=200).json()]
        self.assertEqual(len(set(used)), 3)


class SiteListReaderTest(unittest.TestCase):
    """The node keys come from the signed site list in a registry."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.registry = test_mirror.FakeRegistry()
        self.addCleanup(self.registry.close)
        self.key = Ed25519PrivateKey.generate()
        (self.folder / "key.pem").write_bytes(self.key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        (self.folder / "public.pem").write_bytes(self.key.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
        from tests.test_sitelist import SILO_A
        (self.folder / "nodes").mkdir()
        (self.folder / "nodes" / "silo-a.json").write_text(json.dumps(SILO_A))
        self.silo_a = SILO_A

    def publish(self, days=30):
        build_site_list(self.folder / "nodes", self.folder / "out", self.folder / "key.pem", days)
        publish_site_list(self.folder / "out", self.registry.address, self.folder / "public.pem")

    def reader(self, key="public.pem"):
        return SiteList(f"http://{self.registry.address}", self.folder / key)

    def test_a_node_key_is_read_from_the_published_list(self):
        self.publish()
        key = self.reader().node_key(self.silo_a["node"])
        self.assertEqual(base64.b64encode(key.public_bytes(serialization.Encoding.DER,
                                                           serialization.PublicFormat.SubjectPublicKeyInfo)).decode(),
                         self.silo_a["signing_key"])
        self.assertIsNone(self.reader().node_key("silo-z"))

    def test_no_list_another_key_or_an_expired_list_gives_no_key(self):
        with self.assertRaises(NoSiteList):
            self.reader().node_key("silo-a")
        self.publish()
        other = Ed25519PrivateKey.generate()
        (self.folder / "other.pem").write_bytes(other.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
        with self.assertRaisesRegex(NoSiteList, "not signed with this key"):
            self.reader("other.pem").node_key("silo-a")
        reader = self.reader()
        reader.node_key(self.silo_a["node"])
        reader._document = {**reader._document, "expires_at": "2020-01-01T00:00:00+00:00"}
        reader._read_at = reader.clock()
        self.assertIsNotNone(reader.node_key(self.silo_a["node"]))  # read again, in date


if __name__ == "__main__":
    unittest.main()
