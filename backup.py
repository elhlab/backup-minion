#!/usr/bin/python3

# File: /opt/backup-minion/backup.py
# Description: A 'backup-minion' for proxmox-backup-client

import os
import string
import subprocess
import textwrap
import time
import logging

from typing import Literal, Union, TypedDict
from concurrent.futures import ThreadPoolExecutor

import yaml

logging.basicConfig(
    level=os.environ.get("LOGLEVEL", "INFO").upper(), handlers=[logging.StreamHandler()]
)

for name in ["PBS_PASSWORD", "PBS_REPOSITORY", "PBS_FINGERPRINT"]:
    if os.environ.get(name, None) is None:
        raise ValueError(f"Missing required enviromental variable '{name}'")

CONF_FILE = "./conf.yaml"
VM_SHUTDOWN_TIMEOUT_SECONDS = 600

ALLOWED_ARCHIVE_TYPES = ["pxar", "img", "conf", "log"]
ALLOWED_ARCHIVE_CHARS = string.ascii_letters + string.digits + "-_"


class BackupJob(TypedDict):
    id: int
    sources: dict[str, str]
    dependents: list[str]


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
            raise ValueError(f"Invalid virtual machine. '{vmid}' does not exist.")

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
            raise ValueError(f"Invalid container. '{ctid}' does not exist.")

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
    logging.info(f"Stopping virtual machine '{vmid}'")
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
            f"Unable to stop virtual machine '{vmid}'. Received a nonzero return code.\n{result.stdout}"
        )


def ct_stop(ctid: int):
    logging.info(f"Stopping container '{ctid}'")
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
            f"Unable to stop container '{ctid}'. Received a nonzero return code.\n{result.stdout}"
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
    logging.info(f"Starting virtual machine '{vmid}'")
    result = subprocess.run(
        ["qm", "start", str(vmid)],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"Unable to start virtual machine '{vmid}'. Received a nonzero return code.\n{result.stdout}"
        )


def ct_start(ctid: int):
    logging.info(f"Starting container '{ctid}'")
    result = subprocess.run(
        ["pct", "start", str(ctid)],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"Failed to start container '{ctid}'. Nonzero return code.\n{result.stdout}"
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


def load_config():
    with open(CONF_FILE, "r", encoding="utf8") as f:
        data = yaml.safe_load(f)

    jobs: list[BackupJob] = []
    config: dict[None, None] = {}

    for job in data["backup_jobs"]:
        id = job["id"]

        sources = {}
        for archive, source in job["sources"].items():
            archive_name, archive_type = os.path.splitext(archive)

            if archive_type[1:] not in ALLOWED_ARCHIVE_TYPES:
                raise ValueError(
                    f"Job '{id}': Archive type '{archive_type}' is not allowed."
                )

            if any(char not in ALLOWED_ARCHIVE_CHARS for char in archive_name):
                raise ValueError(
                    f"Job '{id}': Archive name '{archive_name}' contains invalid characters."
                )

            if not os.path.exists(source):
                raise ValueError(
                    f"Job '{id}': Source path '{os.path.abspath(source)}' does not exist."
                )

            sources[archive] = source

        dependents: list[str] = []
        if "dependents" in job:
            for dependent in job["dependents"]:
                if not isinstance(dependent, str):
                    raise ValueError(
                        f"Job '{id}': Dependent '{dependent}' is not a valid machine identifier."
                    )

                dependent_type, dependent_id = dependent.upper().split(":")
                if dependent_type not in ["VM", "CT"]:
                    raise ValueError(
                        f"Job '{id}': Dependent type '{dependent_type}' is not valid. Must be 'VM' or 'CT'."
                    )

                if any(char not in string.digits for char in dependent_id):
                    raise ValueError(
                        f"Job '{id}': Dependent id '{dependent_id}' is not a valid number."
                    )

                status = machine_status(dependent)
                if status is None:
                    raise ValueError(f"Job '{id}': Dependent '{dependent}' does not exist.")

                dependents.append(dependent)

        jobs.append({"id": id, "sources": sources, "dependents": dependents})

    logging.info(f"Loaded {len(jobs)} backup jobs from config.")
    return config, jobs


def format_sources(source: dict[str, str]) -> list[str]:
    return list(f"{archive}:{source_path}" for archive, source_path in source.items())


def run_backup_job(job: BackupJob):
    logging.info(
        f"Starting backup job '{job['id']}' with {len(job['dependents'])} dependents."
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
            logging.info(
                f"Stopping running dependents ({len(running_dependents)} running dependents)"
            )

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
                f"Dependents were shutdown in {time.time() - start_time:.2f} seconds."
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
        ]

        result = subprocess.run(
            backup_cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )

        pretty_command = " ".join(backup_cmd)
        logging.info(f"Running backup command: {pretty_command}\n{result.stdout}")

        if result.returncode != 0:
            raise RuntimeError(f"Backup command failed with a nonzero return code.")
        
    finally:
        if stopped:
            dep_start_time = time.time()

            logging.info(
                f"Starting dependents ({len(stopped)}/{len(job['dependents'])} dependents)"
            )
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
                f"Dependents were started in {time.time() - dep_start_time:.2f} seconds."
            )

    logging.info(
        f"Backup job '{job['id']}' completed in {time.time() - start_time:.2f} seconds."
    )


def main():
    _, jobs = load_config()

    failed_jobs: list[int] = []
    for job in jobs:
        try:
            run_backup_job(job)
        except Exception:
            logging.exception(f"Backup job '{job['id']}' failed.")
            failed_jobs.append(job["id"])

    if failed_jobs:
        logging.error(
            f"{len(failed_jobs)} of {len(jobs)} backup jobs failed: "
            + ", ".join(map(str, failed_jobs))
        )
        
        raise SystemExit(1)


if __name__ == "__main__":
    main()
