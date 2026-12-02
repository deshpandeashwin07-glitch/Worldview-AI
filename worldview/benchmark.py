"""Hardware check and local AI benchmark.

Run on the laptop with:   python -m worldview benchmark
Add --ollama to also time the local model (Ollama must be installed and running).

Writes a JSON report to data/benchmarks/ so results can be compared after
a RAM upgrade.
"""

from __future__ import annotations

import json
import logging
import platform
import shutil
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

import psutil

from worldview.ai.provider import AIUnavailable, OllamaProvider

log = logging.getLogger(__name__)
GB = 1024 ** 3

# Approximate RAM a 4-bit model needs while running (model + working memory).
MODEL_RAM_GB = {"1-1.5B": 1.5, "3-4B": 3.5, "7-8B": 6.0}

SAMPLE_ARTICLE = (
    "A ransomware attack on a regional hospital network disrupted patient services across three "
    "states on Monday, officials said. The group behind the attack claimed it stole records of "
    "about 1.2 million patients, though the hospital said the number was still being verified. "
    "National cybersecurity agencies issued an advisory urging healthcare providers to patch a "
    "remote-access vulnerability that investigators believe was used to gain entry."
)
SAMPLE_PROMPT = (
    "Using only the article below, write: (1) a one-sentence headline, (2) a two-sentence summary, "
    "(3) two risks for the healthcare industry. Do not add facts that are not in the article.\n\n"
    f"ARTICLE:\n{SAMPLE_ARTICLE}"
)


@dataclass
class HardwareReport:
    timestamp: str
    os: str
    python: str
    cpu: str
    physical_cores: int | None
    logical_cores: int | None
    ram_total_gb: float
    ram_available_gb: float
    disk_free_gb: float
    model_fit: dict[str, str] = field(default_factory=dict)
    recommendation: str = ""
    ollama: dict | None = None


def _cpu_name() -> str:
    name = platform.processor() or ""
    if not name or name in {"x86_64", "AMD64", "i386"}:
        try:  # Linux
            for line in Path("/proc/cpuinfo").read_text().splitlines():
                if line.startswith("model name"):
                    return line.split(":", 1)[1].strip()
        except OSError:
            pass
    return name or platform.machine()


def hardware_report(data_dir: Path) -> HardwareReport:
    vm = psutil.virtual_memory()
    data_dir.mkdir(parents=True, exist_ok=True)
    disk = shutil.disk_usage(data_dir)
    total = vm.total / GB
    avail = vm.available / GB

    fit = {}
    for size, need in MODEL_RAM_GB.items():
        if avail >= need + 0.5:
            fit[size] = "fits now"
        elif total >= need + 3.0:   # Windows itself needs about 3 GB
            fit[size] = "fits if other apps are closed"
        else:
            fit[size] = "too large for this RAM"

    if fit["7-8B"] != "too large for this RAM":
        rec = "A 7-8B model is possible. Start with a 3-4B model and compare quality."
    elif fit["3-4B"] != "too large for this RAM":
        rec = "Use a 3-4B model (for example qwen2.5:3b) in a scheduled daily batch."
    elif fit["1-1.5B"] != "too large for this RAM":
        rec = "Only a 1-1.5B model fits. Use AI provider 'none' or a 1.5B model for short tasks."
    else:
        rec = "Run without an AI model (provider 'none')."

    return HardwareReport(
        timestamp=datetime.now().isoformat(timespec="seconds"),
        os=f"{platform.system()} {platform.release()} ({platform.machine()})",
        python=platform.python_version(),
        cpu=_cpu_name(),
        physical_cores=psutil.cpu_count(logical=False),
        logical_cores=psutil.cpu_count(logical=True),
        ram_total_gb=round(total, 1),
        ram_available_gb=round(avail, 1),
        disk_free_gb=round(disk.free / GB, 1),
        model_fit=fit,
        recommendation=rec,
    )


def ollama_benchmark(provider: OllamaProvider, runs: int = 2) -> dict:
    """Time the local model on a short, realistic summarisation prompt."""
    ok, msg = provider.available()
    if not ok:
        return {"status": "skipped", "reason": msg}
    results = []
    ram_before = psutil.virtual_memory().available / GB
    for i in range(runs):
        start = time.perf_counter()
        try:
            gen = provider.generate(SAMPLE_PROMPT)
        except AIUnavailable as exc:
            return {"status": "failed", "reason": str(exc)}
        wall = time.perf_counter() - start
        results.append({"run": i + 1, "wall_seconds": round(wall, 1),
                        "output_tokens": gen.output_tokens,
                        "tokens_per_second": round(gen.tokens_per_second, 1)})
        log.info("Ollama run %d: %.1fs, %.1f tokens/s", i + 1, wall, gen.tokens_per_second)
    ram_after = psutil.virtual_memory().available / GB
    # First run includes loading the model; use the last run as the steady-state figure.
    steady = results[-1]
    per_story_min = round((steady["wall_seconds"] * 3) / 60, 1)  # a full assessment ~3x this prompt
    return {
        "status": "ok",
        "model": provider.model,
        "runs": results,
        "ram_used_by_model_gb": round(max(ram_before - ram_after, 0), 1),
        "estimated_minutes_per_assessment": per_story_min,
        "estimated_stories_in_45_minutes": int(45 / per_story_min) if per_story_min else None,
        "sample_output": gen.text[:600],
    }


def save_report(report: HardwareReport, data_dir: Path) -> Path:
    out_dir = data_dir / "benchmarks"
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"benchmark_{datetime.now():%Y%m%d_%H%M%S}.json"
    path.write_text(json.dumps(asdict(report), indent=2), encoding="utf-8")
    return path
