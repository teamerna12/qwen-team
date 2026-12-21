"""Cheap, read-only preflight checks. Never fetch or install dependencies."""
import ctypes
import os
from pathlib import Path
import shutil
import tempfile

import qwen_agent


def available_ram_mib():
    if os.name != "nt":
        return None
    class MemoryStatus(ctypes.Structure):
        _fields_ = [("length", ctypes.c_uint32), ("load", ctypes.c_uint32)] + [
            (key, ctypes.c_uint64) for key in
            ("total_phys", "avail_phys", "total_page", "avail_page",
             "total_virtual", "avail_virtual", "avail_extended")
        ]
    status = MemoryStatus(length=ctypes.sizeof(MemoryStatus))
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        return None
    return status.avail_phys // (1024 * 1024)


def model_memory_problem(profile, ram_mib, gpu_mib, running=()):
    """A lower bound based on known weight files, not a guarantee of KV-cache fit."""
    config = qwen_agent.MODEL_PROFILES[profile]
    if config["alias"] in running or ram_mib is None or gpu_mib is None:
        return None
    weight_mib = sum(size for _, size in config["required_files"]) / (1024 * 1024)
    reserve_mib = 4096
    if weight_mib + reserve_mib > ram_mib + gpu_mib:
        return (f"{config['alias']}: weights alone need {weight_mib / 1024:.1f} GiB plus "
                f"4 GiB headroom; only {(ram_mib + gpu_mib) / 1024:.1f} GiB estimated free "
                "across RAM and VRAM. Select a smaller local model or an approved backup.")
    return None


def check_test_runtime(command, workspace, config, env):
    """Check the selected runner, not just the host. Never run a repository test in Doctor."""
    docker = qwen_agent._is_docker_sandbox(config)
    label = "Docker image" if docker else "Windows host"
    try:
        argv = qwen_agent._parse_direct_argv(
            command, extra_env=env, workspace=workspace, resolve_host_exe=not docker,
        )
        if not argv:
            return None
        name = qwen_agent._normalize_exe_token(argv[0])
        python_module = argv[2] if name == "python" and len(argv) > 2 and argv[1] == "-m" else None
        if not docker:
            if not Path(argv[0]).is_file() and not shutil.which(argv[0], path=(env or {}).get("PATH")):
                return f"Validation executable '{name}' is not available in the {label}. Choose a working runner."
            if python_module != "pytest":
                return None
        # Probe only fixed tool/version combinations, in a disposable empty directory.
        probes = {
            "python": ["python", "--version"], "pytest": ["pytest", "--version"],
            "npm": ["npm", "--version"], "pnpm": ["pnpm", "--version"],
            "yarn": ["yarn", "--version"], "node": ["node", "--version"],
            "cargo": ["cargo", "--version"], "go": ["go", "version"],
            "dotnet": ["dotnet", "--version"], "java": ["java", "-version"],
        }
        probe = probes.get(name)
        if not probe:
            return None
        if python_module == "pytest":
            probe = ["python" if docker else argv[0], "-I", "-c",
                     "import importlib.util,sys; sys.exit(importlib.util.find_spec('pytest') is None)"]
        with tempfile.TemporaryDirectory(prefix="qwen-runtime-check-") as tmp:
            result = qwen_agent._run_process_tree(
                probe, cwd=Path(tmp), timeout=18, sandbox=True, sandbox_config=config,
            )
        if int(result.get("exit_code", 1)) != 0 or result.get("timed_out"):
            tool = python_module if python_module == "pytest" else name
            return f"Validation runtime '{tool}' did not start in the {label}. Check the configured runner or approved local image."
    except (OSError, ValueError, TypeError) as exc:
        return f"Could not verify the validation runtime in the {label}: {exc}"
    return None

