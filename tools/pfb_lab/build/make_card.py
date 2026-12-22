"""Pack only the hardware image, host test, and reference data for hft02."""
from hashlib import sha256
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

image = Path("pfb.xclbin")
with image.open("rb") as f:
    if f.read(7) != b"xclbin2":
        raise SystemExit("Unexpected xclbin header. Inspect the Vitis link log.")
    f.seek(0)
    digest = sha256()
    for block in iter(lambda: f.read(1024 * 1024), b""):
        digest.update(block)
print("pfb.xclbin SHA-256", digest.hexdigest())
with ZipFile("PFB_Card.zip.tmp", "x", ZIP_DEFLATED, compresslevel=1) as z:
    z.write("card.py", "__main__.py")
    for name in ("pfb.xclbin", "host.cpp", "tones.job", "golden.records", "platform.txt",
                 "xclbin-info.txt", "CARD.md"):
        if name == "xclbin-info.txt" and not Path(name).exists():
            continue
        z.write(name)
    z.writestr("image.sha256", digest.hexdigest() + "\n")
with ZipFile("PFB_Card.zip.tmp") as z:
    if z.testzip() is not None:
        raise SystemExit("Transfer archive failed its checksum test")
Path("PFB_Card.zip.tmp").rename("PFB_Card.zip")
