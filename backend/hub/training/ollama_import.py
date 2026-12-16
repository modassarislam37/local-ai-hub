"""Getting an mlx-lm fine-tune into Ollama, with what was learned the hard way.

* ``mlx_lm fuse`` must run with ``--dequantize``: fused 4-bit MLX weights cannot be imported.
* Ollama imports safetensors only for some architectures (Qwen3, Llama, Gemma …, not Qwen2 /
  Qwen2.5 as of Ollama 0.35-0.40). ``check_architecture`` reads the base model's config.json
  *before* training, so nobody waits half an hour for an import that cannot work.
* A Mac can have two Ollamas (the desktop app and Homebrew) at different versions. ``ollama
  create`` must be the CLI that belongs to the server the hub talks to, or the model lands in a
  store the server never reads. ``find_cli`` prefers the CLI whose version matches the server,
  and ``OLLAMA_HOST`` is set to the hub's Ollama address.
"""
from __future__ import annotations

import asyncio
import json
import re
import shutil
from pathlib import Path

import httpx

# Architectures Ollama's safetensors importer accepted in testing (0.35.1 app, 0.40.22 CLI).
IMPORTABLE = {
    "LlamaForCausalLM", "Qwen3ForCausalLM", "Qwen3NextForCausalLM", "Gemma4ForCausalLM",
    "Gemma4ForConditionalGeneration", "Glm4MoeLiteForCausalLM", "Lfm3ForCausalLM",
}
KNOWN_UNSUPPORTED = {"Qwen2ForCausalLM": "Qwen2 / Qwen2.5"}
CANDIDATES = ("/Applications/Ollama.app/Contents/Resources/ollama", "/opt/homebrew/bin/ollama",
              "/usr/local/bin/ollama", "/usr/bin/ollama")
_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def strip_ansi(line: str) -> str:
    return _ANSI.sub("", line)


def _read_config(base: str) -> dict:
    p = Path(base).expanduser()
    if p.is_dir():
        return json.loads((p / "config.json").read_text(encoding="utf-8"))
    from huggingface_hub import hf_hub_download  # installed with mlx-lm

    return json.loads(Path(hf_hub_download(base, "config.json")).read_text(encoding="utf-8"))


async def check_architecture(base: str) -> tuple[bool | None, str]:
    """(importable?, message). None when the config could not be read (offline, typo …)."""
    try:
        conf = await asyncio.to_thread(_read_config, base)
    except Exception as exc:  # noqa: BLE001
        return None, f"could not read {base}/config.json ({type(exc).__name__}: {exc})"
    archs = conf.get("architectures") or []
    if any(a in IMPORTABLE for a in archs):
        return True, f"architecture {', '.join(archs)} can be imported into Ollama"
    known = next((KNOWN_UNSUPPORTED[a] for a in archs if a in KNOWN_UNSUPPORTED), None)
    family = known or ", ".join(archs) or "unknown"
    return False, (f"Ollama cannot import fine-tuned {family} models ({', '.join(archs) or 'no architecture'}). "
                   "Choose a Qwen3, Llama or Gemma trainee (e.g. qwen3:8b → mlx-community/Qwen3-8B-4bit), or switch "
                   "the program to method 'dataset' and train elsewhere.")


async def _version(argv: list[str]) -> str | None:
    try:
        proc = await asyncio.create_subprocess_exec(*argv, "--version", stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.STDOUT)
        out, _ = await asyncio.wait_for(proc.communicate(), 15)
    except (OSError, asyncio.TimeoutError):
        return None
    m = re.search(r"(?:client version is|version is)\s+(\d+\.\d+\.\d+)", out.decode(errors="replace"))
    return m.group(1) if m else None


async def server_version(base_url: str) -> str | None:
    try:
        async with httpx.AsyncClient(timeout=5) as c:
            r = await c.get(base_url.rstrip("/") + "/api/version")
            return r.json().get("version")
    except Exception:  # noqa: BLE001
        return None


async def find_cli(base_url: str) -> tuple[str | None, str]:
    """The ollama executable to use with this server, and why."""
    found = []
    for path in [*CANDIDATES, shutil.which("ollama")]:
        if path and Path(path).is_file() and path not in found:
            found.append(path)
    if not found:
        return None, "no ollama command-line tool found"
    want = await server_version(base_url)
    for path in found:
        if want and await _version([path]) == want:
            return path, f"{path} matches the server (Ollama {want})"
    return found[0], (f"{found[0]} (no CLI matches server version {want}; update Ollama so the app and "
                      "command-line tool are the same version)" if want else found[0])


def ollama_tag(name: str, round_no: int | None = None) -> str:
    base = re.sub(r"[^a-z0-9._-]+", "-", name.lower()).strip("-") or "trainee"
    return f"{base}:r{round_no}" if round_no is not None else base


def mark_mlx_quantization(model_dir: Path | str) -> None:
    """Name the quantization mode in an MLX model's config.json.

    mlx-lm writes {"group_size", "bits"} only; Ollama's MLX runner needs "mode" too and otherwise
    fails with "Invalid quantization mode ''". mlx-lm's own default is affine.
    """
    import json

    cfg_path = Path(model_dir) / "config.json"
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    changed = False
    for key in ("quantization", "quantization_config"):
        if isinstance(cfg.get(key), dict) and not cfg[key].get("mode"):
            cfg[key]["mode"] = "affine"
            changed = True
    if changed:
        cfg_path.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
