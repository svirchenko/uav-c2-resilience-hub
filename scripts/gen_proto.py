"""Generate Python Protobuf/gRPC and mypy stubs from proto/uav_edge/v1/edge_link.proto."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
PROTO_DIR = REPO_ROOT / "proto" / "uav_edge" / "v1"
OUT_DIR = REPO_ROOT / "src" / "uav_c2" / "gateway" / "proto"


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    init_file = OUT_DIR / "__init__.py"
    if not init_file.exists():
        init_file.write_text(
            '"""Generated Protobuf and gRPC stubs for uav_edge.v1."""\n',
            encoding="utf-8",
        )

    cmd = [
        sys.executable,
        "-m",
        "grpc_tools.protoc",
        f"-I{PROTO_DIR}",
        f"--python_out={OUT_DIR}",
        f"--grpc_python_out={OUT_DIR}",
        f"--mypy_out={OUT_DIR}",
        f"--mypy_grpc_out={OUT_DIR}",
        str(PROTO_DIR / "edge_link.proto"),
    ]
    bin_dir = str(Path(sys.executable).parent)
    env = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
    }
    subprocess.run(cmd, check=True, env=env)

    # Convert protoc's top-level import into package-relative import for clean packaging.
    grpc_py = OUT_DIR / "edge_link_pb2_grpc.py"
    content = grpc_py.read_text(encoding="utf-8")
    fixed = content.replace(
        "import edge_link_pb2 as edge__link__pb2",
        "from . import edge_link_pb2 as edge__link__pb2",
    )
    grpc_py.write_text(fixed, encoding="utf-8")
    print(f"Generated Python gRPC stubs in {OUT_DIR}")


if __name__ == "__main__":
    main()
