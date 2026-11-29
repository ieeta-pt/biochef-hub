
import os
import csv
import json
import time
import shutil
import tempfile
import subprocess
from pathlib import Path
from threading import Thread
from http.server import HTTPServer, SimpleHTTPRequestHandler
from urllib.parse import urlencode

import dotenv

from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import Select, WebDriverWait
from selenium.common.exceptions import TimeoutException

from publish.publish import get_oras_client

dotenv.load_dotenv()

REGISTRY_USERNAME = os.getenv("REGISTRY_USERNAME", "username")
REGISTRY_PASSWORD = os.getenv("REGISTRY_PASSWORD", "password")
REGISTRY_INSECURE = os.getenv("REGISTRY_INSECURE", "true").lower() == "true"
ORAS_AUTH_BACKEND = os.getenv("ORAS_AUTH_BACKEND", "token")
CATALOG_PACKAGE = os.getenv("CATALOG_PACKAGE", "biochef-plugins")

BROWSER_URL = os.getenv(
    "BROWSER_URL",
    "http://localhost:8000/benchmarks/execution_times_aioli.html"
)

def run_native(tool_bin, command, workdir, stdout_mode):
    output_path = Path(workdir) / "output.txt"

    if stdout_mode not in ("capture", "discard", "file"):
        raise ValueError(f"Invalid stdout_mode: {stdout_mode}")

    if stdout_mode == "capture":
        stdout_target = subprocess.PIPE
    elif stdout_mode == "discard":
        stdout_target = subprocess.DEVNULL
    else:
        stdout_target = open(output_path, "w")

    try:
        start = time.perf_counter_ns()

        result = subprocess.run(
            [str(tool_bin)] + command.split(),
            cwd=workdir,
            stdout=stdout_target,
            stderr=subprocess.PIPE,
            timeout=5*60,
        )

        elapsed = (time.perf_counter_ns() - start) / 1e6

    finally:
        if stdout_mode == "file":
            stdout_target.close()

    if result.returncode:
        raise subprocess.CalledProcessError(
            result.returncode,
            result.args,
            stderr=result.stderr,
        )

    return elapsed


def run_node(tool_bin, command, workdir, stdout_mode, files):
    spec_path = Path(workdir) / "spec.json"

    spec_path.write_text(json.dumps({
        "argv": command.split(),
        "cwd": str(Path(workdir).resolve()),
        "stdout_mode": stdout_mode,
        "input_files": [str(Path(f).resolve()) for f in files],
        "output_file": "output.txt",
    }))

    env = os.environ.copy()
    env["NODE_OPTIONS"] = "--max-old-space-size=8192"

    result = subprocess.run(
        [
            "node",
            "benchmarks/execution_times_node.js",
            str(tool_bin.with_suffix(".js")),
            str(spec_path),
        ],
        capture_output=True,
        text=True,
        env=env,
        timeout=5*60,
    )

    if result.returncode != 0:
        raise RuntimeError(
            f"Node.js execution failed (exit code {result.returncode})\n"
            f"STDOUT:\n{result.stdout}\n"
            f"STDERR:\n{result.stderr}"
        )

    result = json.loads(result.stdout)

    if not result["completed"] or result["exitCode"] != 0:
        raise RuntimeError(result["stderr"])

    return result["elapsed_ms"]


def run_browser(driver, tool_repo, command, files, stdout_mode, registry_url):
    if not registry_url.startswith(("http://", "https://")):
        protocol = "http://" if "localhost" in registry_url else "https://"
        registry_url = protocol + registry_url

    base_url = driver.current_url.split("?")[0]
    driver.get(f"{base_url}?{urlencode({'registry_url': registry_url})}")

    wait = WebDriverWait(driver, 5*60)

    wait.until(lambda d: d.find_element(By.ID, "toolSelect").is_enabled())

    Select(driver.find_element(By.ID, "toolSelect")).select_by_value(
        f"{CATALOG_PACKAGE}-{tool_repo}"
    )

    Select(driver.find_element(By.ID, "outputMode")).select_by_value(
        stdout_mode
    )

    for file in files:
        driver.find_element(By.ID, "inputFile").send_keys(
            str(Path(file).resolve())
        )

    args_input = driver.find_element(By.ID, "args")
    args_input.clear()
    args_input.send_keys(command)

    driver.execute_script(
        'document.getElementById("execution_time").textContent = "";'
    )

    driver.execute_script("window.benchmarkError = null;")
    driver.find_element(By.ID, "run").click()
    
    wait.until(lambda d: (
        d.execute_script("return window.benchmarkError !== null;")
        or d.find_element(By.ID, "execution_time").text.startswith("Elapsed:")
    ))

    error = driver.execute_script("return window.benchmarkError;")

    if error:
        raise RuntimeError(error)

    return float(
        driver.find_element(By.ID, "execution_time").text
        .replace("Elapsed:", "")
        .replace("ms", "")
        .strip()
    )


def benchmark(
    substrate,
    tool_repo,
    command,
    files,
    scenario_name,
    preparation_runs,
    measured_runs,
    stdout_mode,
    registry_url,
    tool_bin=None,
    workdir=None,
    driver=None,
):
    results = []

    for run in range(1, preparation_runs + measured_runs + 1):

        elapsed = None
        status = "success"

        try:
            if substrate == "native":
                elapsed = run_native(
                    tool_bin, command, workdir, stdout_mode
                )

            elif substrate == "nodejs":
                elapsed = run_node(
                    tool_bin, command, workdir, stdout_mode, files
                )

            else:
                browser_command = command

                for file in files:
                    browser_command = browser_command.replace(
                        str(Path(file).resolve()),
                        Path(file).name
                    )

                elapsed = run_browser(
                    driver,
                    tool_repo,
                    browser_command,
                    files,
                    stdout_mode,
                    registry_url
                )

        except (subprocess.TimeoutExpired, TimeoutException):
            status = "timeout"

        except Exception as exc:
            status = "error"
            print(f"Error: {exc}")

        run_type = (
            "preparation" if run <= preparation_runs else "measured"
        )

        run_number = (
            run if run_type == "preparation"
            else run - preparation_runs
        )

        if elapsed is None and status == "success":
            status = "timeout"

        print(
            f"[{substrate.upper()}] {scenario_name} | "
            f"{run_type} run {run_number} | "
            f"{f'{elapsed:.4f} ms' if elapsed is not None else status.upper()}"
        )

        if run_type == "measured":
            results.append({
                "tool": tool_repo,
                "scenario": scenario_name,
                "substrate": substrate,
                "run_number": run_number,
                "elapsed_ms": (
                    f"{elapsed:.4f}" if elapsed is not None else ""
                ),
                "status": status,
            })

    return results


def create_browser(browser, headless):
    if browser == "firefox":
        options = webdriver.FirefoxOptions()

        if headless:
            options.add_argument("--headless")

        driver = webdriver.Firefox(options=options)

    else:
        options = webdriver.ChromeOptions()

        if headless:
            options.add_argument("--headless=new")

        driver = webdriver.Chrome(options=options)

    driver.set_script_timeout(5*60)
    driver.get(BROWSER_URL)

    return driver


class SilentHTTPRequestHandler(SimpleHTTPRequestHandler):
    def log_message(self, format, *args):
        pass



def benchmark_execution_times(
    benchmark_config,
    output,
    registry_url,
    headless,
):
    oras_client = get_oras_client(registry_url)

    tool_repo = benchmark_config["tool"]
    runs = benchmark_config["runs"]
    warmup = benchmark_config["warmup"]
    substrates = benchmark_config["substrates"]

    results = []
    all_results = []

    with tempfile.TemporaryDirectory() as tmpdir:
        oras_client.pull(
            target=(
                f"{registry_url}/{CATALOG_PACKAGE}-"
                f"{tool_repo}:latest"
            ),
            outdir=tmpdir,
        )

        bundle = json.loads(
            (Path(tmpdir) / "bundle.json").read_text()
        )

        tool_bin = Path(tmpdir) / bundle["bin"]
        tool_bin.chmod(tool_bin.stat().st_mode | 0o111)

        httpd = HTTPServer(
            ("localhost", 8000),
            SilentHTTPRequestHandler,
        )

        server_thread = Thread(
            target=httpd.serve_forever,
            daemon=True,
        )

        server_thread.start()
        Path(output).write_text("")

        try:
            for scenario in benchmark_config["scenarios"]:
                scenario_name = scenario.get("name", "default")
                stdout_mode = scenario.get("stdout_mode", "file")

                scenario_dir = Path(tmpdir) / scenario_name
                scenario_dir.mkdir(parents=True, exist_ok=True)

                try:
                    files = [
                        Path(file).resolve()
                        for file in scenario.get("files", [])
                    ]

                    command = scenario["command"].format(files=files)

                    print(f"\nRunning scenario: {scenario_name}")
                    print(f"Command: {command}")

                    for substrate in substrates:
                        if substrate.startswith("browser_"):
                            browser = substrate.replace("browser_", "")
                            driver = create_browser(browser, headless)
                            extra_args = {"driver": driver}
                        else:
                            driver = None
                            extra_args = {
                                "tool_bin": tool_bin,
                                "workdir": scenario_dir,
                            }

                        try:
                            results.extend(benchmark(
                                substrate,
                                tool_repo,
                                command,
                                files,
                                scenario_name,
                                warmup,
                                runs,
                                stdout_mode,
                                registry_url,
                                **extra_args,
                            ))
                        finally:
                            if driver is not None:
                                driver.quit()

                    with open(output, "a", newline="") as f:
                        writer = csv.DictWriter(
                            f,
                            fieldnames=[
                                "tool",
                                "scenario",
                                "substrate",
                                "run_number",
                                "elapsed_ms",
                                "status"
                            ],
                        )

                        if f.tell() == 0:
                            writer.writeheader()

                        writer.writerows(results)

                    all_results.extend(results)
                    results.clear()

                    print(f"\nResults saved to {output}")

                finally:
                    shutil.rmtree(scenario_dir, ignore_errors=True)

        finally:
            httpd.shutdown()
            server_thread.join()
            httpd.server_close()

    return all_results
