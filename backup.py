#!/usr/bin/python3

# File: /opt/backup-minion/backup.py
# Description: A 'backup-minion' for proxmox-backup-client

import os
import string
import subprocess
import textwrap
import time
import logging

from dataclasses import dataclass, field
from typing import Literal, Optional, Union, TypedDict
from concurrent.futures import ThreadPoolExecutor

try:
    import yaml
except ModuleNotFoundError:
    raise SystemExit("PyYAML is missing. Install it with: apt install python3-yaml")


CONF_FILE = "./conf.yaml"
VM_SHUTDOWN_TIMEOUT_SECONDS = 600

ALLOWED_ARCHIVE_TYPES = ["pxar", "img", "conf", "log"]
ALLOWED_ARCHIVE_CHARS = string.ascii_letters + string.digits + "-_"

for name in ["PBS_PASSWORD", "PBS_REPOSITORY", "PBS_FINGERPRINT"]:
    if os.environ.get(name, None) is None:
        raise ValueError(f"Missing required enviromental variable '{name}'")
    
logging.basicConfig(
    level=os.environ.get("LOGLEVEL", "INFO").upper(),
    handlers=[logging.StreamHandler()],
    format="%(asctime)s %(levelname)-5s %(message)s",
    datefmt="%H:%M:%S",
)

class BackupJob(TypedDict):
    id: int
    sources: dict[str, str]
    dependents: list[str]
    keyfile: Optional[str]
    encrypt: bool


@dataclass
class Config:
    jobs: list[BackupJob] = field(default_factory=list)
    invalid_jobs: list[str] = field(default_factory=list)  # ids (or "#<n>" without a valid id) of jobs that failed to load


def qm_list() -> dict[str, tuple[int, str, Union[Literal["running", "stopped"], str]]]:
    result = subprocess.run(
        ["qm", "list"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    result.check_returncode()

    results = {}
    lines = result.stdout.splitlines()[1:]
    for line in lines:
        parts = line.split()

        vmid = parts[0]
        name = parts[1]
        status = parts[2]

        results[vmid] = (vmid, name, status)

    return results


def ct_list() -> dict[str, tuple[int, str, Union[Literal["running", "stopped"], str]]]:
    result = subprocess.run(
        ["pct", "list"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    result.check_returncode()

    results = {}
    lines = result.stdout.splitlines()[1:]
    for line in lines:
        parts = line.split()

        ctid = parts[0]
        status = parts[1]

        # The 3rd column may contain a Lock parameter, which may be missing.
        name = parts[3] if len(parts) > 3 else parts[2]

        results[ctid] = (ctid, name, status)

    return results


def list_machines() -> (
    dict[str, tuple[str, str, Union[Literal["running", "stopped"], str]]]
):
    containers = ct_list()
    vms = qm_list()

    results = {
        **{
            f"CT:{ctid}": (f"CT:{ctid}", values[1], values[2])
            for ctid, values in containers.items()
        },
        **{
            f"VM:{vmid}": (f"VM:{vmid}", values[1], values[2])
            for vmid, values in vms.items()
        },
    }

    return results


def qm_status(
    vmid: int, ensure_valid: bool = False
) -> Union[Literal["running", "stopped"], str] | None:
    result = subprocess.run(
        ["qm", "status", str(vmid)],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )

    if result.returncode != 0:
        if ensure_valid:
            raise ValueError(f"VM:{vmid} does not exist.")

        return None

    return result.stdout.split(":")[-1].strip()


def ct_status(
    ctid: int, ensure_valid: bool = False
) -> Union[Literal["running", "stopped"], str] | None:
    result = subprocess.run(
        ["pct", "status", str(ctid)],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )

    if result.returncode != 0:
        if ensure_valid:
            raise ValueError(f"CT:{ctid} does not exist.")

        return None

    return result.stdout.split(":")[-1].strip()


def machine_status(machine_something: str, ensure_valid: bool = False):
    machine_type, machine_id = machine_something.split(":")
    machine_id = int(machine_id)

    if machine_type == "VM":
        return qm_status(machine_id, ensure_valid=ensure_valid)
    elif machine_type == "CT":
        return ct_status(machine_id, ensure_valid=ensure_valid)
    else:
        raise ValueError(
            f"Unknown machine type: '{machine_type}'. Expected 'VM' or 'CT'."
        )


def qm_stop(vmid: int):
    logging.info(f"Shutting down VM:{vmid}")
    result = subprocess.run(
        [
            "qm",
            "shutdown",
            str(vmid),
            "--timeout",
            str(VM_SHUTDOWN_TIMEOUT_SECONDS),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"'qm shutdown {vmid}' exited with code {result.returncode}.\n{result.stdout}"
        )


def ct_stop(ctid: int):
    logging.info(f"Shutting down CT:{ctid}")
    result = subprocess.run(
        [
            "pct",
            "shutdown",
            str(ctid),
            "--timeout",
            str(VM_SHUTDOWN_TIMEOUT_SECONDS),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"'pct shutdown {ctid}' exited with code {result.returncode}.\n{result.stdout}"
        )


def stop_machine(machine_something: str):
    machine_type, machine_id = machine_something.split(":")
    machine_id = int(machine_id)

    if machine_type == "VM":
        return qm_stop(machine_id)
    elif machine_type == "CT":
        return ct_stop(machine_id)
    else:
        raise ValueError(
            f"Unknown machine type: '{machine_type}'. Expected 'VM' or 'CT'."
        )


def qm_start(vmid: int):
    logging.info(f"Starting VM:{vmid}")
    result = subprocess.run(
        ["qm", "start", str(vmid)],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"'qm start {vmid}' exited with code {result.returncode}.\n{result.stdout}"
        )


def ct_start(ctid: int):
    logging.info(f"Starting CT:{ctid}")
    result = subprocess.run(
        ["pct", "start", str(ctid)],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"'pct start {ctid}' exited with code {result.returncode}.\n{result.stdout}"
        )


def start_machine(machine_something: str):
    machine_type, machine_id = machine_something.split(":")
    machine_id = int(machine_id)

    if machine_type == "VM":
        return qm_start(machine_id)
    elif machine_type == "CT":
        return ct_start(machine_id)
    else:
        raise ValueError(
            f"Unknown machine type: '{machine_type}'. Expected 'VM' or 'CT'."
        )


def validate_path(value: object, ensure_file: bool = False) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Expected a non-empty path, got {value!r}.")

    if not os.path.exists(value):
        raise ValueError(f"'{os.path.abspath(value)}' does not exist.")

    if ensure_file and not os.path.isfile(value):
        raise ValueError(f"'{os.path.abspath(value)}' is not a file.")

    return value


def get_encryption(
    settings: dict,
    default_encrypt: bool = False,
    default_keyfile: Optional[str] = None,
) -> tuple[bool, Optional[str]]:
    encrypt = settings.get("encrypt", default_encrypt)
    if not isinstance(encrypt, bool):
        raise ValueError("'encrypt' must be true or false.")

    keyfile = settings.get("keyfile", default_keyfile)
    if "keyfile" in settings:
        try:
            keyfile = validate_path(keyfile, ensure_file=True)
        except ValueError as e:
            raise ValueError(f"'keyfile': {e}") from e

    if encrypt and (keyfile is None):
        raise ValueError("'encrypt' is true but no 'keyfile' is set.")

    if "keyfile" in settings and "encrypt" not in settings and not encrypt:
        raise ValueError("'keyfile' is ignored because 'encrypt' is implicitly false; set 'encrypt' explicitly or remove 'keyfile'.")

    return encrypt, keyfile


def load_job(job: dict, g_encrypt: bool, g_keyfile: Optional[str]) -> BackupJob:
    id = job["id"]

    sources = {}
    for archive, source in job["sources"].items():
        archive_name, archive_type = os.path.splitext(archive)

        if archive_type[1:] not in ALLOWED_ARCHIVE_TYPES:
            raise ValueError(
                f"Archive type '{archive_type}' is not allowed."
            )

        if any(char not in ALLOWED_ARCHIVE_CHARS for char in archive_name):
            raise ValueError(
                f"Archive name '{archive_name}' contains invalid characters."
            )

        sources[archive] = validate_path(source)

    dependents: list[str] = []
    if "dependents" in job:
        for dependent in job["dependents"]:
            if not isinstance(dependent, str):
                raise ValueError(
                    f"Dependent '{dependent}' is not a valid machine identifier."
                )

            dependent = dependent.upper()
            dependent_type, dependent_id = dependent.split(":")
            if dependent_type not in ["VM", "CT"]:
                raise ValueError(
                    f"Dependent type '{dependent_type}' is not valid. Must be 'VM' or 'CT'."
                )

            if any(char not in string.digits for char in dependent_id):
                raise ValueError(
                    f"Dependent id '{dependent_id}' is not a valid number."
                )

            status = machine_status(dependent)
            if status is None:
                raise ValueError(f"Dependent '{dependent}' does not exist.")

            dependents.append(dependent)

    encrypt, keyfile = get_encryption(job, g_encrypt, g_keyfile)

    return {"id": id, "sources": sources, "dependents": dependents, "keyfile": keyfile, "encrypt": encrypt}


def load_config() -> Config:
    with open(CONF_FILE, "r", encoding="utf8") as f:
        data = yaml.safe_load(f)

    config = Config()

    g_encrypt, g_keyfile = get_encryption(data)

    for index, job in enumerate(data["backup_jobs"], start=1):
        try:
            config.jobs.append(load_job(job, g_encrypt, g_keyfile))
        except Exception as e:
            name = job.get("id", f"#{index}")
            logging.error(f"Skipping job '{name}' ({type(e).__name__}):\n{textwrap.indent(str(e), '    ')}")
            config.invalid_jobs.append(name)

    logging.info(f"Loaded {len(config.jobs)} of {len(config.jobs) + len(config.invalid_jobs)} backup job(s) from config.")
    return config


def format_sources(source: dict[str, str]) -> list[str]:
    return list(f"{archive}:{source_path}" for archive, source_path in source.items())


def run_backup_job(job: BackupJob):
    logging.info(
        f"── Job '{job['id']}' ({len(job['dependents'])} dependent(s)) ──"
    )

    start_time = time.time()
    running_dependents: list[str] = []
    for dependent in job["dependents"]:
        status = machine_status(dependent, ensure_valid=True)

        if status == "running":
            running_dependents.append(dependent)

    stopped: list[str] = []
    try:
        if running_dependents:
            with ThreadPoolExecutor() as pool:
                futures = { d: pool.submit(stop_machine, d) for d in running_dependents }

                stopped = [ d for d, f in futures.items() if f.exception() is None ]
                failed = { d: f.exception() for d, f in futures.items() if f.exception() is not None }

                if failed:
                    details = "\n".join(
                        f"  {mid}\n{textwrap.indent(str(err).strip(), '    ')}"
                        for mid, err in failed.items()
                    )
                    logging.error(
                        f"Failed to shut down {len(failed)} of {len(running_dependents)} dependents:\n{details}"
                    )

                    raise RuntimeError(f"{len(failed)} dependent(s) failed to shut down.")

            logging.info(
                f"Dependents shut down in {time.time() - start_time:.2f}s"
            )

        backup_cmd = [
            "proxmox-backup-client",
            "backup",
            *format_sources(job["sources"]),
            "--backup-time",
            str(int(time.time())),
            "--backup-type",
            "host",
            "--backup-id",
            str(job["id"]),
            "--crypt-mode",
            "encrypt" if job["encrypt"] else "none",
        ]

        if job["encrypt"] and job["keyfile"]:
            backup_cmd.extend(["--keyfile", job["keyfile"]])

        logging.info(f"Running: {' '.join(backup_cmd)}")

        backup_start_time = time.time()
        result = subprocess.run(
            backup_cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        backup_duration = time.time() - backup_start_time

        output = "\n".join(line.rstrip() for line in result.stdout.strip().splitlines())
        output = textwrap.indent(output, "    ")
        if output:
            output = "\n" + output

        if result.returncode != 0:
            logging.error(
                f"Backup failed after {backup_duration:.2f}s (exit code {result.returncode}){output}"
            )
            raise RuntimeError(
                f"proxmox-backup-client exited with code {result.returncode}."
            )

        logging.info(f"Backup finished in {backup_duration:.2f}s{output}")
        
    finally:
        if stopped:
            dep_start_time = time.time()

            with ThreadPoolExecutor() as pool:
                futures = { d: pool.submit(start_machine, d) for d in stopped }

                failed = { d: f.exception() for d, f in futures.items() if f.exception() is not None }

                if failed:
                    details = "\n".join(
                        f"  {mid}\n{textwrap.indent(str(err).strip(), '    ')}"
                        for mid, err in failed.items()
                    )
                    logging.error(
                        f"Failed to start {len(failed)} of {len(stopped)} dependents:\n{details}"
                    )

                    raise RuntimeError(f"{len(failed)} dependent(s) failed to start.")

            logging.info(
                f"Dependents started in {time.time() - dep_start_time:.2f}s"
            )

    logging.info(
        f"Job '{job['id']}' completed in {time.time() - start_time:.2f}s"
    )


def main():
    config = load_config()

    failed_jobs: list[str | int] = list(config.invalid_jobs)
    for job in config.jobs:
        try:
            run_backup_job(job)
        except Exception:
            logging.exception(f"Job '{job['id']}' failed.")
            failed_jobs.append(job["id"])

    if failed_jobs:
        logging.error(
            f"{len(failed_jobs)} of {len(config.jobs) + len(config.invalid_jobs)} backup job(s) failed: "
            + ", ".join(f"'{job_id}'" for job_id in failed_jobs)
        )
        
        raise SystemExit(1)


if __name__ == "__main__":
    main()
