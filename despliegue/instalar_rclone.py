"""Instala `rclone` en la imagen de la copia en la nube (#127): una versión FIJA, bajada de su página oficial de
versiones y comprobada contra el SHA-256 que va escrito en el Dockerfile (los mismos que publica rclone en su
`SHA256SUMS`). Si el hash no coincide, la imagen no se construye.

    python instalar_rclone.py <versión> <sha256 amd64> <sha256 arm64> [<destino, por defecto /usr/local/bin/rclone>]
"""
from __future__ import annotations

import hashlib
import io
import platform
import stat
import sys
import urllib.request
import zipfile
from pathlib import Path

ARQUITECTURAS = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}


def verificar(datos: bytes, esperado: str) -> None:
    real = hashlib.sha256(datos).hexdigest()
    if real != esperado.lower():
        raise SystemExit(f"✗ el SHA-256 de lo bajado ({real}) no es el esperado ({esperado}): no se instala")


def binario_del_zip(datos: bytes) -> bytes:
    with zipfile.ZipFile(io.BytesIO(datos)) as z:
        nombres = [n for n in z.namelist() if n.rsplit("/", 1)[-1] == "rclone" and not n.endswith("/")]
        if len(nombres) != 1:
            raise SystemExit(f"✗ el zip trae {len(nombres)} archivos «rclone», se esperaba 1")
        return z.read(nombres[0])


def main(argv: list[str]) -> int:
    version, sha_amd64, sha_arm64, *resto = argv
    arq = ARQUITECTURAS.get(platform.machine().lower())
    if arq is None:
        raise SystemExit(f"✗ arquitectura sin rclone fijado: {platform.machine()}")
    url = f"https://github.com/rclone/rclone/releases/download/v{version}/rclone-v{version}-linux-{arq}.zip"
    with urllib.request.urlopen(url, timeout=120) as r:                      # noqa: S310 (https fijo, hash comprobado)
        datos = r.read()
    verificar(datos, sha_amd64 if arq == "amd64" else sha_arm64)
    destino = Path(resto[0] if resto else "/usr/local/bin/rclone")
    destino.write_bytes(binario_del_zip(datos))
    destino.chmod(destino.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    print(f"✓ rclone {version} ({arq}) instalado en {destino}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
