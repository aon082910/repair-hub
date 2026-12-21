#!/bin/sh
# Start the image, wait until its own health check passes, then use the parts that depend on the CPU.
#   sh .github/scripts/smoke-test.sh IMAGE
# SMOKE_WAIT: seconds to wait for "healthy" (default 90; use more when the CPU is emulated).
set -eu
image=$1
name="repair-hub-smoke-$$"
trap 'docker rm -f -v "$name" >/dev/null 2>&1 || true' EXIT

docker run -d --name "$name" --health-interval 3s "$image" >/dev/null
state=starting
waited=0
while [ "$state" != healthy ] && [ "$waited" -lt "${SMOKE_WAIT:-90}" ]; do
  sleep 3
  waited=$((waited + 3))
  state=$(docker inspect -f '{{.State.Status}} {{.State.Health.Status}}' "$name")
  case "$state" in
    *" healthy") state=healthy ;;
    exited*|dead*) break ;;
  esac
done
if [ "$state" != healthy ]; then
  echo "not healthy after ${waited}s: $state"
  docker logs --tail 50 "$name"
  exit 1
fi
echo "healthy after ${waited}s on $(docker exec "$name" uname -m)"

# PDF output, images, password hashes and encryption all use compiled libraries.
docker exec -i "$name" python - <<'EOF'
import io
import argon2, bcrypt, qrcode
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from xhtml2pdf import pisa

out = io.BytesIO()
assert not pisa.CreatePDF("<h1>Invoice</h1><p>Total: 10.00</p>", dest=out).err
assert out.getvalue().startswith(b"%PDF")
qrcode.make("test").save(io.BytesIO())
argon2.PasswordHasher().hash("test")
bcrypt.hashpw(b"test", bcrypt.gensalt(4))
AESGCM(AESGCM.generate_key(256)).encrypt(b"0" * 12, b"test", None)
print("PDF, QR code, password hashes and encryption work")
EOF
