
import gzip
import shutil
import subprocess
import tempfile
import urllib.request
import zipfile

from pathlib import Path


# ---------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------

OUTPUT_DIR = Path("files")

FASTA_DIR = OUTPUT_DIR / "fasta"
FASTQ_DIR = OUTPUT_DIR / "fastq"

DATASETS_CLI = "./datasets"

FASTA_ACCESSION = "GCF_000001405.40"

FASTQ_URL = (
    "https://ftp.sra.ebi.ac.uk/vol1/fastq/"
    "DRR002/DRR002005/DRR002005.fastq.gz"
)

FASTA_SIZES_MB = [1, 10, 100, 1000, 2000, 3000]
FASTQ_SIZES_MB = [1, 10, 100, 1000, 2000, 3000]


# ---------------------------------------------------------------------
# FASTA
# ---------------------------------------------------------------------

def download_fasta(destination):
    if destination.exists():
        print(f"Skipping FASTA download: {destination} already exists")
        return

    print(f"Downloading human genome ({FASTA_ACCESSION})...")

    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        archive = tmp / "genome.zip"

        subprocess.run(
            [
                DATASETS_CLI,
                "download",
                "genome",
                "accession",
                FASTA_ACCESSION,
                "--include",
                "genome",
                "--filename",
                str(archive),
            ],
            check=True,
        )

        with zipfile.ZipFile(archive) as z:
            fasta_files = [
                name for name in z.namelist()
                if name.endswith("_genomic.fna")
                and f"/{FASTA_ACCESSION}/" in name
            ]

            if not fasta_files:
                raise FileNotFoundError(
                    f"No genomic FASTA found for {FASTA_ACCESSION}"
                )

            with z.open(fasta_files[0]) as source:
                with destination.open("wb") as output:
                    shutil.copyfileobj(source, output)

    print(
        f"Saved {destination} "
        f"({destination.stat().st_size / 1e6:.2f} MB)"
    )


def create_fasta_datasets(source):
    print("\nCreating FASTA datasets...")

    for size_mb in FASTA_SIZES_MB:
        destination = FASTA_DIR / f"homo_sapiens_{size_mb:04d}MB.fasta"

        if destination.exists():
            print(f"Skipping {destination}: already exists")
            continue

        target_size = size_mb * 1_000_000
        written = 0

        with source.open("rb") as src, destination.open("wb") as dst:
            for line in src:
                if written + len(line) > target_size:
                    break

                dst.write(line)
                written += len(line)

        print(
            f"{destination.name}: "
            f"{written / 1_000_000:.2f} MB"
        )

# ---------------------------------------------------------------------
# FASTQ
# ---------------------------------------------------------------------

def download_fastq(destination):
    if destination.exists() and destination.stat().st_size >= 2_046_760_494:
        print(f"FASTQ source already downloaded: {destination}")
        return

    print("Downloading FASTQ dataset (DRR002005)...")

    while True:
        result = subprocess.run([
            "curl",
            "-L",
            "--fail",
            "--retry", "5",
            "--retry-delay", "10",
            "--connect-timeout", "30",
            "--max-time", "3600",
            "-C", "-",
            "-o", str(destination),
            FASTQ_URL,
        ])

        if result.returncode == 0:
            break

        print(
            f"Download interrupted (exit code {result.returncode}). "
            "Retrying from the existing partial file in 15 seconds..."
        )
        import time
        time.sleep(15)

    print(f"Downloaded FASTQ source: {destination}")

def create_fastq_datasets(source):
    print("\nCreating FASTQ datasets...")

    for size_mb in FASTQ_SIZES_MB:
        destination = FASTQ_DIR / f"reads_{size_mb:04d}MB.fastq"

        if destination.exists():
            print(f"Skipping {destination}: already exists")
            continue

        target_size = size_mb * 1_000_000
        written = 0

        with gzip.open(source, "rb") as src, destination.open("wb") as dst:
            while written < target_size:
                record = [src.readline() for _ in range(4)]

                if not record[0]:
                    break

                if any(not line for line in record):
                    raise ValueError("Incomplete FASTQ record")

                if not record[0].startswith(b"@"):
                    raise ValueError("Invalid FASTQ header")

                if not record[2].startswith(b"+"):
                    raise ValueError("Invalid FASTQ separator")

                record_size = sum(map(len, record))

                # Do not split FASTQ records.
                if written + record_size > target_size:
                    break

                dst.writelines(record)
                written += record_size

        print(
            f"{destination.name}: "
            f"{written / 1_000_000:.2f} MB"
        )


# ---------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------

def main():
    FASTA_DIR.mkdir(parents=True, exist_ok=True)
    FASTQ_DIR.mkdir(parents=True, exist_ok=True)

    fasta_source = FASTA_DIR / "homo_sapiens.fasta"
    fastq_source = FASTQ_DIR / "DRR002005.fastq.gz"

    if not Path(DATASETS_CLI).is_file():
        raise FileNotFoundError(
            "The NCBI Datasets CLI was not found at './datasets'.\n"
            "Download it from: "
            "https://www.ncbi.nlm.nih.gov/datasets/docs/v2/download-and-install/"
        )
        
    download_fasta(fasta_source)
    create_fasta_datasets(fasta_source)

    download_fastq(fastq_source)
    create_fastq_datasets(fastq_source)

    print("\nAll datasets are ready!")


if __name__ == "__main__":
    main()
