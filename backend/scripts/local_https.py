"""Create project-local HTTPS certificates without changing Windows trust."""
import argparse
from datetime import datetime, timedelta, timezone
import ipaddress
from pathlib import Path
import ssl
import urllib.request

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

DIRECTORY = Path(__file__).resolve().parents[2] / "data" / "local-tls"


def generate():
    DIRECTORY.mkdir(parents=True, exist_ok=True)
    if all((DIRECTORY / name).is_file() for name in ("ca.pem", "localhost.pem", "localhost-key.pem")):
        certificate = x509.load_pem_x509_certificate((DIRECTORY / "localhost.pem").read_bytes())
        try:
            certificate.extensions.get_extension_for_class(x509.AuthorityKeyIdentifier)
            if certificate.not_valid_after_utc > datetime.now(timezone.utc) + timedelta(days=7):
                return
        except x509.ExtensionNotFound:
            pass
    now = datetime.now(timezone.utc)
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "ShopSync local development CA")])
    ca = (x509.CertificateBuilder().subject_name(ca_name).issuer_name(ca_name).public_key(ca_key.public_key())
          .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(minutes=5))
          .not_valid_after(now + timedelta(days=365)).add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
          .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False)
          .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
          .add_extension(x509.KeyUsage(True, False, False, False, False, True, True, False, False), critical=True)
          .sign(ca_key, hashes.SHA256()))
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    certificate = (x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")]))
                   .issuer_name(ca_name).public_key(key.public_key()).serial_number(x509.random_serial_number())
                   .not_valid_before(now - timedelta(minutes=5)).not_valid_after(now + timedelta(days=365))
                   .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
                   .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
                   .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
                   .add_extension(x509.KeyUsage(True, False, True, False, False, False, False, False, False), critical=True)
                   .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), critical=False)
                   .add_extension(x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
                   .sign(ca_key, hashes.SHA256()))
    (DIRECTORY / "ca.pem").write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    (DIRECTORY / "localhost.pem").write_bytes(certificate.public_bytes(serialization.Encoding.PEM) + ca.public_bytes(serialization.Encoding.PEM))
    (DIRECTORY / "localhost-key.pem").write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    # The ephemeral CA signing key is deliberately not persisted.
    print("Created local HTTPS certificates. Windows trust was not changed.")


def check():
    context = ssl.create_default_context(cafile=str(DIRECTORY / "ca.pem"))
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=context))
    with opener.open("https://localhost:5443/api/health", timeout=3) as response:
        if response.status != 200:
            raise RuntimeError("HTTPS application check failed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("generate", "check"))
    options = parser.parse_args()
    if options.action == "generate":
        generate()
    else:
        try:
            check()
        except Exception:
            raise SystemExit(1) from None
