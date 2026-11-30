"""A local model directory, pinned by the size and SHA-256 of every file.
Standard library only.

A pin is a local JSON file (never committed: it holds an absolute path). It
names a model directory outside the repository, every file of that directory
with its size and SHA-256, the expected ``model_type`` of ``config.json``,
the dtype and the token ids that are placed in front of every prompt.

``verify_model_dir`` compares the directory with the pin before anything is
loaded and before any optional library is imported. These are consistency
checks against a local file: they show that the directory is the one that was
pinned, not where its content came from.

Every refusal is a ``ModelPinError`` with a fixed reason code. Its message
names files by base name only and never holds a directory.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from .backend import UNAVAILABLE_CODES
from .schema import SchemaError, sha256_hex

ALLOWED_SUFFIXES: Tuple[str, ...] = (".json", ".safetensors", ".txt", ".md")
REQUIRED_FILES: Tuple[str, ...] = ("config.json", "tokenizer.json")
# Exact names accepted without a suffix: pinned and hashed like every other
# file, never opened by the loader.
ALLOWED_NAMES: Tuple[str, ...] = ("LICENSE", "NOTICE")
WEIGHTS_SUFFIX = ".safetensors"
PIN_DTYPES: Tuple[str, ...] = ("float16",)
PIN_REQUIRED_KEYS: Tuple[str, ...] = ("model_dir", "expected_model_type", "dtype",
                                      "prepend_token_ids", "files")
PIN_OPTIONAL_KEYS: Tuple[str, ...] = ("stack", "_note")
PIN_STACK_KEYS: Tuple[str, ...] = ("torch", "transformers", "tokenizers", "safetensors")
MODEL_DECODING = "argmax_mean_logprob_over_menu"

_PLACEHOLDER = re.compile(r"<[^<>]*>")
_HEX64 = re.compile(r"[0-9a-f]{64}")
_READ_CHUNK = 1 << 20
_MAX_SMALL_FILE = 1 << 26          # config.json is parsed; anything larger is refused
_MAX_WEIGHTS_HEADER = 1 << 27      # the JSON header of a weights file


class ModelPinError(SchemaError):
    """The pin or the model directory is refused. ``code`` is the reason, one
    of ``backend.UNAVAILABLE_CODES``; str() is 'code: detail'."""

    def __init__(self, code: str, detail: str = "") -> None:
        if code not in UNAVAILABLE_CODES:
            raise ValueError("the reason code is not one of UNAVAILABLE_CODES")
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code: str = code


@dataclass(frozen=True)
class ModelPin:
    """The content of a pin file."""

    model_dir: Path
    files: Dict[str, Dict[str, Any]]           # name -> {"sha256": str, "size": int}
    expected_model_type: str
    dtype: str
    prepend_token_ids: Tuple[int, ...]
    stack: Dict[str, str]


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _placeholders(pin: ModelPin) -> List[str]:
    """The fields of a pin that still hold a template placeholder (text in
    angle brackets)."""
    found = []
    for name, value in (("model_dir", str(pin.model_dir)),
                        ("expected_model_type", pin.expected_model_type), ("dtype", pin.dtype)):
        if isinstance(value, str) and _PLACEHOLDER.search(value):
            found.append(name)
    for name, entry in pin.files.items():
        digest = entry.get("sha256") if isinstance(entry, Mapping) else None
        if _PLACEHOLDER.search(str(name)) or (isinstance(digest, str)
                                              and _PLACEHOLDER.search(digest)):
            found.append("files")
            break
    if any(isinstance(v, str) and _PLACEHOLDER.search(v) for v in pin.stack.values()):
        found.append("stack")
    return found


def _check_pin_fields(pin: ModelPin) -> None:
    """Types and forms of the pin's fields (no file is touched)."""
    if not isinstance(pin.model_dir, Path) or not str(pin.model_dir):
        raise ModelPinError("model_refused", "model_dir must name a directory")
    if not isinstance(pin.expected_model_type, str) or not pin.expected_model_type:
        raise ModelPinError("model_refused", "expected_model_type must be a non-empty string")
    if pin.dtype not in PIN_DTYPES:
        raise ModelPinError("model_refused", f"dtype must be one of {list(PIN_DTYPES)}")
    if not isinstance(pin.prepend_token_ids, tuple) \
            or not all(_is_int(t) and t >= 0 for t in pin.prepend_token_ids):
        raise ModelPinError("model_refused",
                            "prepend_token_ids must be a list of non-negative integers")
    if not isinstance(pin.files, Mapping) or not pin.files:
        raise ModelPinError("model_refused", "files must name at least one file")
    for name, entry in pin.files.items():
        if not isinstance(name, str) or not name or name in (".", "..") \
                or any(sep in name for sep in ("/", "\\", "\0")):
            raise ModelPinError("model_refused", "files must be named by plain file names")
        if not isinstance(entry, Mapping) or set(entry) != {"sha256", "size"}:
            raise ModelPinError("model_refused",
                                f"{name}: the entry must hold exactly sha256 and size")
        if not isinstance(entry["sha256"], str) or not _HEX64.fullmatch(entry["sha256"]):
            raise ModelPinError("model_refused",
                                f"{name}: sha256 must be 64 lowercase hex characters")
        if not _is_int(entry["size"]) or entry["size"] < 0:
            raise ModelPinError("model_refused", f"{name}: size must be a non-negative integer")
    if not isinstance(pin.stack, Mapping) or not set(pin.stack) <= set(PIN_STACK_KEYS) \
            or not all(isinstance(v, str) and v for v in pin.stack.values()):
        raise ModelPinError("model_refused", "stack maps "
                            f"{list(PIN_STACK_KEYS)} to exact version strings")


def pin_from_mapping(data: Any) -> ModelPin:
    """Build a pin from the parsed content of a pin file. A template that
    still holds a placeholder is refused as ``model_placeholder``; any other
    malformed content as ``model_refused``."""
    if not isinstance(data, Mapping):
        raise ModelPinError("model_refused", "the pin must be a JSON object")
    missing = [k for k in PIN_REQUIRED_KEYS if k not in data]
    unknown = sorted(set(data) - set(PIN_REQUIRED_KEYS) - set(PIN_OPTIONAL_KEYS))
    if missing or unknown:
        raise ModelPinError("model_refused", f"the pin has missing keys {missing} and "
                            f"unknown keys {unknown}")
    files = data["files"]
    stack = data.get("stack", {})
    prepend = data["prepend_token_ids"]
    if not isinstance(data["model_dir"], str) or not isinstance(files, Mapping) \
            or not isinstance(stack, Mapping) or not isinstance(prepend, (list, tuple)):
        raise ModelPinError("model_refused", "the pin has a field of the wrong type")
    pin = ModelPin(model_dir=Path(data["model_dir"]),
                   files={str(n): (dict(e) if isinstance(e, Mapping) else e)
                          for n, e in files.items()},
                   expected_model_type=data["expected_model_type"], dtype=data["dtype"],
                   prepend_token_ids=tuple(prepend), stack=dict(stack))
    held = _placeholders(pin)
    if held:
        raise ModelPinError("model_placeholder", f"placeholders are left in {held}")
    _check_pin_fields(pin)
    return pin


def load_model_pin(path: Path) -> ModelPin:
    """Read a pin file. An absent or unreadable file is ``model_config_missing``."""
    path = Path(path)
    try:
        raw = path.read_bytes()
    except OSError:
        raise ModelPinError("model_config_missing", f"{path.name} cannot be read") from None
    try:
        data = json.loads(raw.decode("utf-8"))
    except ValueError:
        raise ModelPinError("model_refused", f"{path.name} is not a UTF-8 JSON file") from None
    return pin_from_mapping(data)


# ---------------------------------------------------------------- the directory
def _inside(path: Path, root: Path) -> bool:
    """True when ``path`` is ``root`` or lies below it (links resolved)."""
    a = os.path.normcase(os.path.realpath(str(path)))
    b = os.path.normcase(os.path.realpath(str(root)))
    try:
        return os.path.commonpath([a, b]) == b
    except ValueError:              # different drives
        return False


def _is_link(path: str) -> bool:
    """A symbolic link or, where the platform has them, a directory junction."""
    if os.path.islink(path):
        return True
    junction = getattr(os.path, "isjunction", None)
    return bool(junction and junction(path))


def _plain_directory(model_dir: Path, repo_root: Path) -> None:
    """An absolute, existing plain directory outside the repository, without
    a symbolic link."""
    if not model_dir.is_absolute():
        raise ModelPinError("model_refused", "model_dir must be an absolute path")
    try:
        mode = os.lstat(str(model_dir)).st_mode
    except OSError:
        raise ModelPinError("model_missing", "the model directory does not exist") from None
    if _is_link(str(model_dir)) or not stat.S_ISDIR(mode):
        raise ModelPinError("model_refused", "model_dir must be a plain directory")
    if _inside(model_dir, repo_root):
        raise ModelPinError("model_refused",
                            "the model directory must lie outside the repository")
    with os.scandir(str(model_dir)) as entries:
        links = sorted(e.name for e in entries if _is_link(e.path))
    if links:
        raise ModelPinError("model_refused", f"{links[0]} is a link")


def _entries(model_dir: Path) -> Tuple[List[str], List[str]]:
    """(regular files, other entries) of the directory, by name."""
    files, others = [], []
    with os.scandir(str(model_dir)) as entries:
        for entry in entries:
            (files if entry.is_file(follow_symlinks=False) else others).append(entry.name)
    return sorted(files), sorted(others)


def _check_names(names: Sequence[str]) -> None:
    """Allowed suffixes or allowed exact names only, and the files a model
    directory must hold."""
    for name in sorted(names):
        if name in ALLOWED_NAMES:
            continue
        if os.path.splitext(name)[1] not in ALLOWED_SUFFIXES:
            raise ModelPinError("model_refused", f"{name}: only the suffixes "
                                f"{list(ALLOWED_SUFFIXES)} are accepted")
    for required in REQUIRED_FILES:
        if required not in names:
            raise ModelPinError("model_refused", f"{required} is required")
    if not any(name.endswith(WEIGHTS_SUFFIX) for name in names):
        raise ModelPinError("model_refused", f"a {WEIGHTS_SUFFIX} file is required")


def _hash_file(path: Path) -> Tuple[int, str]:
    """(size, SHA-256) of a file, streamed."""
    digest = hashlib.sha256()
    size = 0
    with open(path, "rb") as fh:
        while True:
            block = fh.read(_READ_CHUNK)
            if not block:
                break
            size += len(block)
            digest.update(block)
    return size, digest.hexdigest()


def _config_facts(model_dir: Path, expected_sha256: Optional[str]) -> Dict[str, Any]:
    """Parse ``config.json`` with ``json`` (the bytes that are parsed are the
    bytes that were hashed) and refuse a hook for code that is not part of
    the library. Returns the parsed object."""
    path = model_dir / "config.json"
    try:
        if path.stat().st_size > _MAX_SMALL_FILE:
            raise ModelPinError("model_refused", "config.json is too large")
        raw = path.read_bytes()
    except OSError:
        raise ModelPinError("model_missing", "config.json cannot be read") from None
    if expected_sha256 is not None and hashlib.sha256(raw).hexdigest() != expected_sha256:
        raise ModelPinError("model_changed", "config.json (sha256)")
    try:
        config = json.loads(raw.decode("utf-8"))
    except ValueError:
        raise ModelPinError("model_refused", "config.json is not a UTF-8 JSON file") from None
    if not isinstance(config, dict):
        raise ModelPinError("model_refused", "config.json must hold a JSON object")
    return config


def _has_key(obj: Any, key: str) -> bool:
    if isinstance(obj, dict):
        return key in obj or any(_has_key(v, key) for v in obj.values())
    if isinstance(obj, list):
        return any(_has_key(v, key) for v in obj)
    return False


def _weights_element_count(path: Path) -> int:
    """The number of stored tensor elements of one weights file, read from
    its JSON header with the standard library (no tensor data is read)."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(8)
            length = int.from_bytes(head, "little")
            if len(head) != 8 or not 0 < length <= _MAX_WEIGHTS_HEADER:
                raise ValueError("header length")
            raw = fh.read(length)
        if len(raw) != length:
            raise ValueError("header")
        header = json.loads(raw.decode("utf-8"))
        total = 0
        for name, entry in header.items():
            if name == "__metadata__":
                continue
            count = 1
            for dim in entry["shape"]:
                if not _is_int(dim) or dim < 0:
                    raise ValueError("shape")
                count *= dim
            total += count
        return total
    except OSError:
        raise ModelPinError("model_missing", f"{path.name} cannot be read") from None
    except (ValueError, KeyError, TypeError, AttributeError):
        raise ModelPinError("model_refused", f"{path.name} has no readable header") from None


def model_record(pin: ModelPin) -> Dict[str, Any]:
    """The path-free description of a pinned model: digests, the dtype and
    the number of stored tensor elements (read from the headers of the weights
    files). It holds no name and no directory."""
    files = {name: {"sha256": entry["sha256"], "size": entry["size"]}
             for name, entry in sorted(pin.files.items())}
    weights = sorted(name for name in files if name.endswith(WEIGHTS_SUFFIX))
    if not weights or any(required not in files for required in REQUIRED_FILES):
        raise ModelPinError("model_refused", "the pin lacks a required file")
    if len(weights) == 1:
        weights_sha256 = files[weights[0]]["sha256"]
    else:
        weights_sha256 = sha256_hex([[name, files[name]["sha256"]] for name in weights])
    return {"kind": "causal_lm", "sampling": None, "decoding": MODEL_DECODING,
            "format": "safetensors", "trust_remote_code": False,
            "files_digest": sha256_hex(files), "weights_sha256": weights_sha256,
            "tokenizer_sha256": files["tokenizer.json"]["sha256"],
            "config_sha256": files["config.json"]["sha256"], "dtype": pin.dtype,
            "param_count": sum(_weights_element_count(pin.model_dir / name)
                               for name in weights)}


def verify_model_dir(pin: ModelPin, *, repo_root: Path) -> Dict[str, Any]:
    """Compare the model directory with the pin and return the model record.

    Refusals, in this order: a placeholder left in the pin
    (``model_placeholder``); a directory that is relative, a link or inside
    the repository, or that holds a link (``model_refused``), or that does
    not exist (``model_missing``); an entry that is not pinned
    (``model_unexpected_file``) or a pinned file that is absent
    (``model_missing``); a file name without an accepted suffix (other than
    the exact names ``LICENSE`` and ``NOTICE``), or a
    directory without its required files (``model_refused``); a size or
    SHA-256 that differs (``model_changed``); a ``model_type`` other than the
    expected one (``model_refused``) or a hook for code outside the library
    in ``config.json`` (``model_remote_code``). Nothing is imported and
    nothing is loaded."""
    held = _placeholders(pin)
    if held:
        raise ModelPinError("model_placeholder", f"placeholders are left in {held}")
    _check_pin_fields(pin)
    model_dir = pin.model_dir
    _plain_directory(model_dir, Path(repo_root))
    present, others = _entries(model_dir)
    unexpected = sorted(set(present) - set(pin.files)) + others
    if unexpected:
        raise ModelPinError("model_unexpected_file", f"{unexpected[0]} is not pinned")
    absent = sorted(set(pin.files) - set(present))
    if absent:
        raise ModelPinError("model_missing", f"{absent[0]} is pinned and absent")
    _check_names(sorted(pin.files))
    for name in sorted(pin.files):
        entry = pin.files[name]
        try:
            if os.stat(str(model_dir / name)).st_size != entry["size"]:
                raise ModelPinError("model_changed", f"{name} (size)")
            size, digest = _hash_file(model_dir / name)
        except OSError:
            raise ModelPinError("model_missing", f"{name} cannot be read") from None
        if size != entry["size"]:
            raise ModelPinError("model_changed", f"{name} (size)")
        if digest != entry["sha256"]:
            raise ModelPinError("model_changed", f"{name} (sha256)")
    config = _config_facts(model_dir, pin.files["config.json"]["sha256"])
    if config.get("model_type") != pin.expected_model_type:
        raise ModelPinError("model_refused",
                            "config.json: model_type is not the expected one")
    if _has_key(config, "auto_map"):
        raise ModelPinError("model_remote_code", "config.json holds an auto_map entry")
    return model_record(pin)


def config_value(pin: ModelPin, key: str) -> Any:
    """One top-level value of the pinned ``config.json`` (``None`` when the
    key is absent); the file must still have its pinned SHA-256."""
    return _config_facts(pin.model_dir, pin.files["config.json"]["sha256"]).get(key)


def stat_snapshot(pin: ModelPin) -> Dict[str, Tuple[int, int]]:
    """name -> (size, modification time in nanoseconds) of every pinned file;
    (-1, -1) for a file that cannot be read."""
    out: Dict[str, Tuple[int, int]] = {}
    for name in sorted(pin.files):
        try:
            st = os.stat(str(pin.model_dir / name))
            out[name] = (int(st.st_size), int(st.st_mtime_ns))
        except OSError:
            out[name] = (-1, -1)
    return out


def changed_since(pin: ModelPin, snapshot: Mapping[str, Tuple[int, int]], *,
                  rehash: bool = True) -> List[str]:
    """The names (sorted) of the files that differ from an earlier
    ``stat_snapshot`` in size or modification time, of entries that are not
    pinned, and, with ``rehash``, of files whose content no longer has the
    pinned size and SHA-256."""
    changed = set()
    now = stat_snapshot(pin)
    for name in pin.files:
        if tuple(snapshot.get(name, (-1, -1))) != now[name] or now[name] == (-1, -1):
            changed.add(name)
    try:
        present, others = _entries(pin.model_dir)
        changed.update(set(present) - set(pin.files))
        changed.update(others)
    except OSError:
        changed.update(pin.files)
    if rehash:
        for name in sorted(set(pin.files) - changed):
            try:
                found = _hash_file(pin.model_dir / name)
            except OSError:
                found = (-1, "")
            if found != (pin.files[name]["size"], pin.files[name]["sha256"]):
                changed.add(name)
    return sorted(changed)


def make_pin(model_dir: Path, *, repo_root: Path, dtype: str = "float16",
             prepend_token_ids: Sequence[int] = ()) -> Dict[str, Any]:
    """Hash a local model directory and return the content of its pin file.

    The directory must be a plain directory outside the repository that holds
    regular files with accepted suffixes only, among them the required ones;
    ``expected_model_type`` is taken from its ``config.json``. Refusals are
    ``ModelPinError`` with the codes of ``verify_model_dir``."""
    model_dir = Path(os.path.abspath(str(model_dir)))
    _plain_directory(model_dir, Path(repo_root))
    present, others = _entries(model_dir)
    if others:
        raise ModelPinError("model_unexpected_file", f"{others[0]} is not a regular file")
    _check_names(present)
    config = _config_facts(model_dir, None)
    if not isinstance(config.get("model_type"), str) or not config["model_type"]:
        raise ModelPinError("model_refused", "config.json names no model_type")
    if _has_key(config, "auto_map"):
        raise ModelPinError("model_remote_code", "config.json holds an auto_map entry")
    files: Dict[str, Dict[str, Any]] = {}
    for name in present:
        try:
            size, digest = _hash_file(model_dir / name)
        except OSError:
            raise ModelPinError("model_missing", f"{name} cannot be read") from None
        files[name] = {"sha256": digest, "size": size}
    data = {"model_dir": str(model_dir), "expected_model_type": config["model_type"],
            "dtype": dtype, "prepend_token_ids": list(prepend_token_ids), "files": files,
            "stack": {}}
    pin_from_mapping(data)
    return data


def write_pin(path: Path, pin: Mapping[str, Any]) -> None:
    """Write the content of a pin file (validated first) as UTF-8 JSON with
    line feeds and a final newline. The file holds an absolute path: it
    belongs in a place that is not committed."""
    pin_from_mapping(pin)
    path = Path(path)
    text = json.dumps(dict(pin), indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    partial = path.with_name(path.name + ".partial")
    with open(partial, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    os.replace(partial, path)
