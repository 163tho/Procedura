"""Blender subprocess boundary and source-free procedural recipe validation."""
import ast
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from evidence import write_json
from progress import waiting

HERE = Path(__file__).resolve().parent

def blender_binary(explicit=None):
    candidates = [explicit, os.environ.get("PROCEDURA_BLENDER_PATH"), shutil.which("blender"),
                  str(Path.home() / "opt/blender/blender")]
    for item in candidates:
        if item and Path(item).is_file():
            return str(Path(item).resolve())
    raise ValueError("Blender not found. Set PROCEDURA_BLENDER_PATH or pass --blender.")

def run_blender(request, blender=None, timeout=600):
    directory = Path(request.get("output", request.get("bundle", "."))).resolve()
    if request["action"] == "fixture":
        directory = Path(request["output"]).resolve().parent
    directory.mkdir(parents=True, exist_ok=True)
    request_path = directory / ("worker_" + request["action"] + ".json")
    log_path = directory / ("worker_" + request["action"] + ".log")
    write_json(request_path, request)
    command = [blender_binary(blender), "--background", "--threads", "4", "--python-exit-code", "1",
               "--python", str(HERE / "blender_worker.py"), "--", str(request_path)]
    with log_path.open("w", encoding="utf-8") as log:
        try:
            with waiting(f"Blender {request['action']}", directory / "worker_progress.json"):
                print(f"Blender log: {log_path}", flush=True)
                result = subprocess.run(command, stdout=log, stderr=subprocess.STDOUT, timeout=timeout)
        except subprocess.TimeoutExpired as error:
            raise RuntimeError(f"Blender timed out after {timeout}s; see {log_path}") from error
    if result.returncode:
        tail = log_path.read_text(encoding="utf-8", errors="replace")[-4000:]
        raise RuntimeError(f"Blender failed ({result.returncode}); see {log_path}\n{tail}")

def validate_recipe(value):
    if not isinstance(value, dict) or not isinstance(value.get("parameters"), dict):
        raise ValueError("Recipe needs a parameters object.")
    code = value.get("code")
    if not isinstance(code, str) or not 1 <= len(code) <= 50000:
        raise ValueError("Recipe code must be 1-50000 characters.")
    json.dumps(value["parameters"], allow_nan=False)
    if len(json.dumps(value["parameters"])) > 16000:
        raise ValueError("Parameters too large; use a compact procedural construction.")
    tree = ast.parse(code)
    functions = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "build_part"]
    if len(functions) != 1 or len(functions[0].args.args) != 1:
        raise ValueError("Define exactly one build_part(params) function.")
    allowed = {"bpy", "math", "mathutils"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import) and any(n.name.split(".")[0] not in allowed for n in node.names):
            raise ValueError("Only bpy, math and mathutils imports are supported in rebuild recipes.")
        if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] not in allowed:
            raise ValueError("Only bpy, math and mathutils imports are supported in rebuild recipes.")
    # A reproducible builder contract, not an OS security sandbox.
    if not isinstance(value.get("remove_ambiguous", False), bool):
        raise ValueError("remove_ambiguous must be boolean.")
    return {"code": code, "parameters": value["parameters"], "note": str(value.get("note", ""))[:2000],
            "remove_ambiguous": value.get("remove_ambiguous", False)}

def python_environment_hint():
    return f"Run with a Python environment containing numpy and Pillow. Current interpreter: {sys.executable}"

