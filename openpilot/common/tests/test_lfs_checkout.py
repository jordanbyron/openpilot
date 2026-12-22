import hashlib
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


class TestLfsCheckout(unittest.TestCase):
  def test_legacy_checkout(self):
    with tempfile.TemporaryDirectory() as directory:
      root = Path(directory)
      shutil.copyfile(Path(__file__).resolve().parents[3] / "lfs.py", root / "lfs.py")

      def run(*args, check=True):
        return subprocess.run(args, cwd=root, capture_output=True, check=check)

      run("git", "init")
      run("git", "config", "core.hooksPath", ".git/hooks")
      run("git", "config", "lfs.fetchexclude", "*")
      data = b"model contents"
      oid = hashlib.sha256(data).hexdigest()
      obj = root / ".git/lfs/objects" / oid[:2] / oid[2:4] / oid
      obj.parent.mkdir(parents=True)
      obj.write_bytes(data)
      model = root / "model.onnx"
      model.write_text(f"version https://git-lfs.github.com/spec/v1\noid sha256:{oid}\nsize {len(data)}\n")
      run("git", "add", model)
      client = (sys.executable, "lfs.py")
      assert run(*client, "verify", check=False).returncode != 0
      run(*client, "ensure")
      assert model.read_bytes() == data
      run(*client, "ensure")
      run(*client, "verify")

      model.write_bytes(data.upper())
      assert run(*client, "ensure", check=False).returncode != 0
      assert model.read_bytes() == data.upper()
      model.unlink()
      assert run(*client, "ensure", check=False).returncode != 0
      model.symlink_to(obj)
      assert run(*client, "ensure", check=False).returncode != 0
