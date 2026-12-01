import re
import json

def validate_fasta(content):
    lines = content.strip().split('\n') if content else []
    if not lines or not lines[0].startswith('>'):
        return False
    sequence = ''.join(lines[1:]).strip()
    return bool(sequence) and bool(re.fullmatch(r'[A-Z*.\-\s]+', sequence, re.I))

def validate_multi_fasta(content):
    if not content: return False
    
    headers = re.findall(r'^>', content, re.M)
    entries = [entry for entry in content.split('>') if entry.strip()]
    if len(headers) != len(entries):
        return False
    return all(validate_fasta('>' + entry.strip()) for entry in entries)

def validate_efa(content):
    if not content:
        return False

    sections = [section.strip() for section in re.split(r'(?=^<)', content, flags=re.M) if section.strip()]
    if not sections:
        return False

    for section in sections:
        lines = section.splitlines()
        if len(lines) < 3 or not lines[0].startswith('<'):
            return False
        if not validate_multi_fasta('\n'.join(lines[1:])):
            return False

    return True

def validate_fastq(content):
    lines = content.strip().split('\n')
    if len(lines) % 4 != 0:
        return False
    for i in range(0, len(lines), 4):
        header, sequence, plus_line, quality = lines[i:i+4]
        if not header.startswith('@') or not plus_line.startswith('+'):
            return False
        if not re.fullmatch(r'[A-Z\s]+', sequence, re.I):
            return False
        if not re.fullmatch(r'[\x21-\x7E]+', quality):
            return False
    return True

def validate_dna(content):
    return bool(re.fullmatch(r'[ACGTN]+', content.strip(), re.I))

def validate_rna(content):
    return bool(re.fullmatch(r'[ACGUN]+', content.strip(), re.I))

def validate_amino_acids(content):
    return bool(re.fullmatch(r'[ACDEFGHIKLMNPQRSTUVWY-]+', content.strip()))

def validate_num(content):
    lines = content.strip().split('\n')
    return all(re.fullmatch(r'[+-]?(\d+(\.\d*)?|\.\d+)', line.strip()) for line in lines)

def validate_bin(content):
    lines = content.strip().split('\n')
    return all(re.fullmatch(r'[01]+', line.strip()) for line in lines)

def validate_packaged_fastq(content):
    # TODO:
    return False

def validate_vcf(content):
    if not content:
        return False

    lines = content.strip().split('\n')
    header_found = False

    for line in lines:
        if line.startswith('##'):
            continue
        
        if line.startswith('#CHROM'):
            header_found = True
            if len(line.split()) < 8:
                return False
            continue
        
        if not header_found:
            return False

        fields = line.split()
        if len(fields) < 8:
            return False

        chrom, pos, _id, ref, alt, qual, flt, info = fields[:8]

        if not pos.isdigit():
            return False

        if not re.fullmatch(r'[ACGTN]+', ref, re.I):
            return False

        # Besides bases, VCF allows no ALT (.), a deletion placeholder (*),
        # symbolic alleles such as <*> or <DEL>, and breakends such as G]2:42].
        if not all(re.fullmatch(r'[ACGTN]+|[.*]|<[^<>]+>|[ACGTN.]*[\[\]].*', a, re.I) for a in alt.split(',')):
            return False

        if qual != '.' and not re.fullmatch(r'\d+(\.\d+)?([eE][-+]?\d+)?', qual):
            return False

    return header_found

def validate_sam(content):
    if not content:
        return False

    lines = content.strip().split('\n')
    for line in lines:
        if line.startswith('@'):  # header
            continue
        
        fields = line.split('\t')
        if len(fields) < 11:
            return False

        qname, flag, rname, pos = fields[0], fields[1], fields[2], fields[3]

        if not flag.isdigit():
            return False

        if not pos.isdigit():
            return False

    return True

def validate_bed(content):
    if not content:
        return False

    lines = content.strip().split('\n')
    for line in lines:
        if line.startswith('track') or line.startswith('browser'):
            continue
        
        fields = line.split()
        if len(fields) < 3:
            return False

        chrom, start, end = fields[:3]

        if not start.isdigit() or not end.isdigit():
            return False

    return True

def validate_gff(content):
    if not content:
        return False

    lines = content.strip().split('\n')
    for line in lines:
        if line.startswith('#'):
            continue
        
        fields = line.split('\t')
        if len(fields) != 9:
            return False

        seqid, source, type_, start, end, score, strand, phase, attributes = fields

        if not start.isdigit() or not end.isdigit():
            return False

        if strand not in ['+', '-', '.']:
            return False

        if phase not in ['0', '1', '2', '.']:
            return False

    return True

def validate_gtf(content):
    if not content:
        return False
    lines = content.strip().split('\n')
    for line in lines:
        if line.startswith('#') or not line.strip():
            continue
        fields = line.split('\t')
        if len(fields) != 9:
            return False
        seqid, source, type_, start, end, score, strand, frame, attributes = fields
        if not start.isdigit() or not end.isdigit():
            return False
        if strand not in ['+', '-', '.']:
            return False
        if frame not in ['0', '1', '2', '.']:
            return False
        # GTF attribute column uses key "value"; quoted-value pairs separated by ';'
        if 'gene_id' not in attributes and 'transcript_id' not in attributes:
            return False
    return True

def validate_paf(content):
    if not content:
        return False
    lines = content.strip().split('\n')
    for line in lines:
        if not line.strip():
            continue
        fields = line.split('\t')
        # PAF requires at least 12 mandatory columns
        if len(fields) < 12:
            return False
        # Numeric fields: query_len, query_start, query_end, target_len,
        # target_start, target_end, matching_bases, alignment_block_len, mapq
        for idx in (1, 2, 3, 6, 7, 8, 9, 10, 11):
            if not fields[idx].lstrip('-').isdigit():
                return False
        if fields[4] not in ('+', '-'):
            return False
        # A target written as a graph path (>s1<s2) makes the line GAF
        if fields[5][:1] in ('>', '<'):
            return False
    return True

def validate_gaf(content):
    if not content or not content.strip():
        return False
    lines = content.strip().split('\n')
    for line in lines:
        if not line.strip():
            continue
        fields = line.split('\t')
        # GAF keeps PAF's 12 mandatory columns; the target is either a graph
        # path such as >s1<s2 or, for a stable rGFA sequence, a plain name
        if len(fields) < 12:
            return False
        for idx in (1, 2, 3, 6, 7, 8, 9, 10, 11):
            if not fields[idx].lstrip('-').isdigit():
                return False
        if fields[4] not in ('+', '-'):
            return False
        if fields[5][:1] in ('>', '<') and not re.fullmatch(r'([<>][^<>\s]+)+', fields[5]):
            return False
    return True

def validate_wig(content):
    if not content or not content.strip():
        return False
    number = r'-?(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?'
    mode = None
    has_data = False
    for line in content.strip().split('\n'):
        line = line.strip()
        if not line or line.startswith('track') or line.startswith('browser'):
            continue
        # bigWigToWig writes a bedGraph-backed bigWig as commented sections
        if line.startswith('#bedGraph section'):
            mode = 'bedGraph'
            continue
        if line.startswith('#'):
            continue
        fields = line.split()
        if fields[0] == 'variableStep':
            if not any(f.startswith('chrom=') for f in fields[1:]):
                return False
            mode = 'variableStep'
            continue
        if fields[0] == 'fixedStep':
            keys = {f.split('=')[0] for f in fields[1:]}
            if not {'chrom', 'start', 'step'} <= keys:
                return False
            mode = 'fixedStep'
            continue
        if mode == 'variableStep':
            ok = len(fields) == 2 and fields[0].isdigit() and re.fullmatch(number, fields[1])
        elif mode == 'fixedStep':
            ok = len(fields) == 1 and re.fullmatch(number, fields[0])
        elif mode == 'bedGraph':
            ok = len(fields) == 4 and fields[1].isdigit() and fields[2].isdigit() and re.fullmatch(number, fields[3])
        else:
            # Data before any declaration is not wiggle
            return False
        if not ok:
            return False
        has_data = True
    return has_data

def validate_gfa(content):
    if not content:
        return False
    lines = content.strip().split('\n')
    has_segment = False
    for line in lines:
        if not line.strip():
            continue
        fields = line.split('\t')
        # Every record starts with a one-letter type. GFA1 uses H/S/L/C/P/W/J,
        # GFA2 adds E/F/G/O/U, and the spec tells readers to skip types they do
        # not know, which tools rely on: miniasm writes 'a' and 'x' records.
        if line[0] != '#' and (len(fields[0]) != 1 or not fields[0].isalpha()):
            return False
        if fields[0] == 'S':
            if len(fields) < 3:
                return False
            has_segment = True
    return has_segment

def validate_rgfa(content):
    # rGFA is GFA whose every segment carries its stable sequence (SN), its
    # offset on it (SO) and its rank (SR), as minigraph writes them
    if not validate_gfa(content):
        return False
    for line in content.strip().split('\n'):
        fields = line.split('\t')
        if fields[0] != 'S':
            continue
        tags = fields[3:]
        if not (any(re.fullmatch(r'SN:Z:\S+', t) for t in tags)
                and any(re.fullmatch(r'SO:i:\d+', t) for t in tags)
                and any(re.fullmatch(r'SR:i:\d+', t) for t in tags)):
            return False
    return True

def validate_list(content):
    if not content.strip(): 
        return False 
    lines = content.splitlines()
    for line in lines:
        if not line.strip(): 
            continue
        seq_id = line.split('\t')[0]        
        if not seq_id or ' ' in seq_id:
            return False
    return True

def validate_clustal(content):
    if not content or not content.strip():
        return False
    lines = content.strip().split('\n')
    # Clustal, MAFFT --clustalout and MAFFT f2cl all open with a CLUSTAL banner
    if not lines[0].startswith('CLUSTAL'):
        return False
    has_sequence = False
    for line in lines[1:]:
        if not line.strip():
            continue
        if line[0].isspace():
            # conservation line under each block: '*', ':', '.' and spaces
            if line.strip(' *:.'):
                return False
            continue
        fields = line.split()
        if len(fields) not in (2, 3):
            return False
        if not re.fullmatch(r'[A-Za-z*.\-]+', fields[1]):
            return False
        if len(fields) == 3 and not fields[2].isdigit():
            return False
        has_sequence = True
    return has_sequence

def _tab_rows(content, columns):
    """The lines of a tab-separated table, split, when each has the given
    number of fields, none empty. Lines that start with # are comments."""
    if not isinstance(content, str) or not content.strip():
        return None
    rows = []
    for line in content.strip().split('\n'):
        line = line.rstrip('\r')
        if not line or line.startswith('#'):
            continue
        fields = line.split('\t')
        if len(fields) != columns or not all(f.strip() for f in fields):
            return None
        rows.append(fields)
    return rows or None

def _dmp_rows(content):
    """The lines of an NCBI .dmp file, split at | and stripped, without the
    empty field after the last |"""
    if not isinstance(content, str) or not content.strip():
        return None
    rows = []
    for line in content.strip().split('\n'):
        line = line.rstrip('\r')
        if not line or line.startswith('#'):
            continue
        fields = [f.strip() for f in line.split('|')]
        if len(fields) > 1 and fields[-1] == '':
            fields.pop()
        rows.append(fields)
    return rows or None

def validate_taxid_map(content):
    """A sequence ID and a taxonomic ID per line"""
    rows = _tab_rows(content, 2)
    return bool(rows) and all(re.fullmatch(r'\S+', s) and re.fullmatch(r'\d+', t) for s, t in rows)

def validate_ncbi_nodes(content):
    """nodes.dmp: a taxonomic ID, its parent and its rank, then any others"""
    rows = _dmp_rows(content)
    return bool(rows) and all(len(r) >= 3 and r[0].isdigit() and r[1].isdigit() and r[2] for r in rows)

def validate_ncbi_names(content):
    """names.dmp: a taxonomic ID, a name, a unique form of it, a class"""
    rows = _dmp_rows(content)
    return bool(rows) and all(len(r) == 4 and r[0].isdigit() and r[1] and r[3] for r in rows)

def validate_taxid_names(content):
    """A taxonomic ID and a name per line"""
    rows = _tab_rows(content, 2)
    return bool(rows) and all(t.isdigit() for t, _ in rows)

def validate_taxid_sizes(content):
    """A taxonomic ID and a genome size per line"""
    rows = _tab_rows(content, 2)
    return bool(rows) and all(t.isdigit() and n.isdigit() for t, n in rows)

CENTRIFUGE_COLUMNS = {'readID', 'seqID', 'taxID', 'taxLevel', 'taxRank', 'taxName', 'score', '2ndBestScore',
                      'hitLength', 'queryLength', 'numMatches', 'readSeq', 'readQual'}

def validate_centrifuge_classification(content):
    """A header of Centrifuge's columns, then lines with as many fields"""
    if not isinstance(content, str) or not content.strip():
        return False
    lines = [line.rstrip('\r') for line in content.strip('\n').split('\n')]
    header = lines[0].split('\t')
    return set(header) <= CENTRIFUGE_COLUMNS and all(len(line.split('\t')) == len(header) for line in lines[1:])

def validate_centrifuge_report(content):
    """name, taxID, taxRank, genomeSize, numReads, numUniqueReads, abundance"""
    if not isinstance(content, str) or not content.strip():
        return False
    lines = [line.rstrip('\r') for line in content.strip('\n').split('\n')]
    if lines[0] != 'name\ttaxID\ttaxRank\tgenomeSize\tnumReads\tnumUniqueReads\tabundance':
        return False
    for line in lines[1:]:
        f = line.split('\t')
        if len(f) != 7 or not all(x.isdigit() for x in f[1:2] + f[3:6]):
            return False
        if not re.fullmatch(r'[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?', f[6]):
            return False
    return True

def validate_snd(content):
    # bhtsne's SND table: optional '#' header, then one row per sample,
    # a name followed by tab-separated numbers, every row the same width
    if not content or not content.strip():
        return False
    width = None
    for line in content.strip().split('\n'):
        if not line.strip() or line.startswith('#'):
            continue
        fields = line.rstrip('\r').split('\t')
        if len(fields) < 2:
            return False
        if width is None:
            width = len(fields)
        elif len(fields) != width:
            return False
        for value in fields[1:]:
            if not re.fullmatch(r'[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?', value):
                return False
    return width is not None

def validate_scoring_matrix(content):
    # NCBI/BLAST substitution matrix: '#' comments, a header of residue
    # letters, then one row per letter with that letter and an integer
    # score for every column (NUC.4.2 has more rows than columns)
    if not content or not content.strip():
        return False
    columns = None
    rows = []
    for line in content.strip().split('\n'):
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        fields = line.split()
        if columns is None:
            if not all(re.fullmatch(r'[A-Za-z*]', f) for f in fields):
                return False
            if len(set(fields)) != len(fields):
                return False
            columns = fields
            continue
        if len(fields) != len(columns) + 1:
            return False
        if not re.fullmatch(r'[A-Za-z*]', fields[0]) or fields[0] in rows:
            return False
        if not all(re.fullmatch(r'[+-]?\d+', f) for f in fields[1:]):
            return False
        rows.append(fields[0])
    return bool(rows)

def validate_json(content):
    if not content or not content.strip():
        return False

    try:
        json.loads(content)
    except json.JSONDecodeError:
        return False

    return True

def validate_fai(content):
    if not content or not content.strip():
        return False

    lines = content.strip().split('\n')
    for line in lines:
        parts = line.split('\t')
        if len(parts) < 5:
            return False
        seq_name, length, offset, line_bases, line_width = parts[:5]
        # Check numeric fields
        if not all(p.isdigit() for p in [length, offset, line_bases, line_width]):
            return False
        # Sequence name should be non-empty
        if not seq_name.strip():
            return False

    return True

def validate_newick(content):
    """Check ordinary Newick syntax, including multiple trees and comments."""

    if not isinstance(content, str):
        return False
    if content.startswith("\ufeff"):
        content = content[1:]
    if not content.strip(" \t\r\n"):
        return False

    tokens = re.compile(r"[ \t\r\n]+|'(?:[^'\r\n]|'')*'|[(),:;]|[^ \t\r\n(),:;\[\]']+")
    number = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
    pos = depth = trees = 0
    state, seen_node = "node", False
    while pos < len(content):
        if content[pos] == "[":
            comments = 1
            pos += 1
            while pos < len(content) and comments:
                comments += (content[pos] == "[") - (content[pos] == "]")
                pos += 1
            if comments:
                return False
            continue
        match = tokens.match(content, pos)
        if not match:
            return False
        token, pos = match.group(), match.end()
        if token[0] in " \t\r\n":
            continue
        if token == "(":
            if state != "node":
                return False
            depth += 1
            seen_node = True
        elif token == ")":
            if not depth or state == "length":
                return False
            depth -= 1
            state = "label"
        elif token == ",":
            if not depth or state == "length":
                return False
            state = "node"
        elif token == ":":
            if state not in ("node", "label", "suffix"):
                return False
            state = "length"
            seen_node = True
        elif token == ";":
            if depth or state == "length":
                return False
            trees += 1
            state, seen_node = "node", False
        elif state == "length":
            if not number.fullmatch(token):
                return False
            state = "end"
        elif state in ("node", "label") and token.replace("\t", "").isprintable():
            state, seen_node = "suffix", True
        else:
            return False
    return trees > 0 and depth == 0 and not seen_node

ALL_TYPES = [
    {'type': 'FASTA', 'validator': validate_fasta},
    {'type': 'Multi-FASTA', 'validator': validate_multi_fasta},
    {'type': 'EFA', 'validator': validate_efa},
    {'type': 'FASTQ', 'validator': validate_fastq},
    {'type': 'PackagedFASTQ', 'validator': validate_packaged_fastq},
    {'type': 'NUM', 'validator': validate_num},
    {'type': 'BIN', 'validator': validate_bin},
    {'type': 'DNA', 'validator': validate_dna},
    {'type': 'RNA', 'validator': validate_rna},
    {'type': 'AminoAcids', 'validator': validate_amino_acids},
    {'type': 'VCF', 'validator': validate_vcf},
    {'type': 'SAM', 'validator': validate_sam},
    {'type': 'BED', 'validator': validate_bed},
    {'type': 'LIST', 'validator': validate_list},
    {'type': 'GFF', 'validator': validate_gff},
    {'type': 'GTF', 'validator': validate_gtf},
    {'type': 'PAF', 'validator': validate_paf},
    {'type': 'GAF', 'validator': validate_gaf},
    {'type': 'RGFA', 'validator': validate_rgfa},
    {'type': 'GFA', 'validator': validate_gfa},
    {'type': 'WIG', 'validator': validate_wig},
    {'type': 'TAXID_MAP', 'validator': validate_taxid_map},
    {'type': 'NCBI_NODES', 'validator': validate_ncbi_nodes},
    {'type': 'NCBI_NAMES', 'validator': validate_ncbi_names},
    {'type': 'TAXID_NAMES', 'validator': validate_taxid_names},
    {'type': 'TAXID_SIZES', 'validator': validate_taxid_sizes},
    {'type': 'CENTRIFUGE_CLASSIFICATION', 'validator': validate_centrifuge_classification},
    {'type': 'CENTRIFUGE_REPORT', 'validator': validate_centrifuge_report},
    {'type': 'JSON', 'validator': validate_json},
    {'type': 'CLUSTAL', 'validator': validate_clustal},
    {'type': 'SND', 'validator': validate_snd},
    {'type': 'FAI', 'validator': validate_fai},
    {'type': 'NEWICK', 'validator': validate_newick},
    {'type': 'SCORING_MATRIX', 'validator': validate_scoring_matrix},
    {'type': 'TEXT', 'validator': lambda x: True},  # Default fallback
]

def detect_data_type(data, expected=[]):
    if not isinstance(data, str):
        return 'UNKNOWN'
    
    # First check types in expected list
    for type_info in ALL_TYPES:
        if type_info['type'] in expected and type_info['validator'](data):
            return type_info['type']

    # Then check remaining types
    for type_info in ALL_TYPES:
        if type_info['type'] == 'TEXT': continue
        if type_info['type'] not in expected and type_info['validator'](data):
            return type_info['type']

    return 'UNKNOWN' if data else None
