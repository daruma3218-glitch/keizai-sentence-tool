"""Per-installation signing and encryption keys. Never put secret material in logs."""
import os
import stat
import tempfile
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


def load(root, *, create=False):
    root = Path(root)
    path = root / ".material-vault-v1"
    # Losing the key must not silently create a second identity.
    if create and not path.exists() and not (root / "material_vault").exists():
        with tempfile.NamedTemporaryFile(dir=root, delete=False) as f:
            tmp = Path(f.name)
            f.write(os.urandom(64))
            f.flush()
            os.fsync(f.fileno())
        try:
            os.link(tmp, path)
        except FileExistsError:
            pass
        finally:
            tmp.unlink(missing_ok=True)
    st = path.lstat()
    if (not stat.S_ISREG(st.st_mode) or st.st_size != 64 or st.st_nlink != 1
            or (os.name == "posix" and (st.st_mode & 0o077 or st.st_uid != os.getuid()))):
        raise ValueError("unsafe vault identity")
    material = path.read_bytes()
    if len(material) != 64:
        raise ValueError("incomplete vault identity")
    return Ed25519PrivateKey.from_private_bytes(material[:32]), material[32:]


def public(root):
    return load(root, create=True)[0].public_key().public_bytes_raw().hex()
