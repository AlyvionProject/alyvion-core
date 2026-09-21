"""Собственный УЦ Alyvion: сертификат Core и клиентские сертификаты агентов.

КАК УСТРОЕН mTLS. Обычный TLS проверяет только сервер. mTLS проверяет обе
стороны: агент предъявляет сертификат, выпущенный этим УЦ, Core — свой.
Токен зачисления нужен только чтобы ПОЛУЧИТЬ сертификат. Дальше токен
не участвует в канале: украденный токен после зачисления бесполезен,
пока не выпущен новый.

Файлы (каталог data/certs):
    ca.key / ca.pem         корень УЦ
    server.key / server.pem сертификат gRPC-сервера
"""

from __future__ import annotations

import ipaddress
import logging
import os
import socket
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from . import config

log = logging.getLogger("core.certs")

CA_KEY = "ca.key"
CA_PEM = "ca.pem"
SERVER_KEY = "server.key"
SERVER_PEM = "server.pem"
ENROLL_KEY = "enroll.key"
ENROLL_PEM = "enroll.pem"
ENROLL_CN = "alyvion-enroll"

_VALIDITY_CA = timedelta(days=3650)
_VALIDITY_LEAF = timedelta(days=825)


def certs_dir() -> Path:
    path = config.DATA_DIR / "certs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def ca_pem_path() -> Path:
    return certs_dir() / CA_PEM


def server_paths() -> tuple[Path, Path]:
    d = certs_dir()
    return d / SERVER_KEY, d / SERVER_PEM


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _load_key(path: Path) -> rsa.RSAPrivateKey:
    data = path.read_bytes()
    return serialization.load_pem_private_key(data, password=None)


def _write_key(path: Path, key: rsa.RSAPrivateKey) -> None:
    path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        )
    )
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _write_cert(path: Path, cert: x509.Certificate) -> None:
    path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))


def _new_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _name(common: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common)])


def fingerprint(cert: x509.Certificate) -> str:
    return cert.fingerprint(hashes.SHA256()).hex()


def ensure_ca() -> None:
    """Создаёт УЦ и серверный сертификат, если их ещё нет."""
    d = certs_dir()
    ca_key_path = d / CA_KEY
    ca_path = d / CA_PEM
    srv_key_path, srv_pem_path = server_paths()

    if not ca_key_path.exists() or not ca_path.exists():
        key = _new_key()
        subject = _name("Alyvion Root CA")
        cert = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(subject)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(_now() - timedelta(minutes=1))
            .not_valid_after(_now() + _VALIDITY_CA)
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(
                x509.KeyUsage(
                    digital_signature=True,
                    content_commitment=False,
                    key_encipherment=False,
                    data_encipherment=False,
                    key_agreement=False,
                    key_cert_sign=True,
                    crl_sign=True,
                    encipher_only=False,
                    decipher_only=False,
                ),
                critical=True,
            )
            .sign(key, hashes.SHA256())
        )
        _write_key(ca_key_path, key)
        _write_cert(ca_path, cert)
        log.info("создан корень УЦ: %s", ca_path)

    if not srv_key_path.exists() or not srv_pem_path.exists():
        issue_server_cert()

    enroll_key = d / ENROLL_KEY
    enroll_pem = d / ENROLL_PEM
    if not enroll_key.exists() or not enroll_pem.exists():
        issue_enroll_bootstrap()
    _write_agent_bundle()


def issue_server_cert() -> None:
    d = certs_dir()
    ca_key = _load_key(d / CA_KEY)
    ca_cert = x509.load_pem_x509_certificate((d / CA_PEM).read_bytes())
    key = _new_key()

    names: list[x509.GeneralName] = [
        x509.DNSName("localhost"),
        x509.DNSName("alyvion-core"),
        x509.IPAddress(ipaddress.IPv4Address("127.0.0.1")),
    ]
    extra = os.environ.get("ALYVION_TLS_HOSTS", "")
    for item in extra.split(","):
        item = item.strip()
        if not item:
            continue
        try:
            names.append(x509.IPAddress(ipaddress.ip_address(item)))
        except ValueError:
            names.append(x509.DNSName(item))
    try:
        names.append(x509.DNSName(socket.gethostname()))
    except OSError:
        pass

    cert = (
        x509.CertificateBuilder()
        .subject_name(_name("alyvion-core"))
        .issuer_name(ca_cert.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(_now() - timedelta(minutes=1))
        .not_valid_after(_now() + _VALIDITY_LEAF)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]),
            critical=False,
        )
        .add_extension(x509.SubjectAlternativeName(names), critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    _write_key(d / SERVER_KEY, key)
    _write_cert(d / SERVER_PEM, cert)
    log.info("выпущен сертификат сервера: %s", d / SERVER_PEM)


def issue_client_cert(agent_id: str) -> tuple[str, str, str, str]:
    """Выпускает клиентский сертификат.

    Возвращает (cert_pem, key_pem, fingerprint_hex, not_after_iso).
    """
    d = certs_dir()
    ca_key = _load_key(d / CA_KEY)
    ca_cert = x509.load_pem_x509_certificate((d / CA_PEM).read_bytes())
    key = _new_key()
    not_after = _now() + _VALIDITY_LEAF

    cert = (
        x509.CertificateBuilder()
        .subject_name(_name(agent_id))
        .issuer_name(ca_cert.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(_now() - timedelta(minutes=1))
        .not_valid_after(not_after)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH]),
            critical=False,
        )
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName(agent_id)]),
            critical=False,
        )
        .sign(ca_key, hashes.SHA256())
    )
    cert_pem = cert.public_bytes(serialization.Encoding.PEM).decode()
    key_pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    return cert_pem, key_pem, fingerprint(cert), not_after.strftime("%Y-%m-%dT%H:%M:%SZ")


def issue_enroll_bootstrap() -> None:
    """Клиентский сертификат только для RPC Enroll.

    grpcio не умеет запросить клиентский сертификат «по желанию»:
    либо всегда, либо никогда. Поэтому зачисление идёт с этим
    служебным сертификатом, а постоянный канал — уже с сертификатом узла.
    """
    cert_pem, key_pem, _, _ = issue_client_cert(ENROLL_CN)
    d = certs_dir()
    (d / ENROLL_PEM).write_text(cert_pem, encoding="utf-8")
    (d / ENROLL_KEY).write_text(key_pem, encoding="utf-8")
    try:
        os.chmod(d / ENROLL_KEY, 0o600)
    except OSError:
        pass
    log.info("выпущен служебный сертификат зачисления: %s", d / ENROLL_PEM)


def _write_agent_bundle() -> None:
    d = certs_dir()
    (d / "alyvion-ca.pem").write_text(
        "# Alyvion trust bundle: CA + служебный сертификат зачисления\n"
        + (d / CA_PEM).read_text(encoding="utf-8")
        + (d / ENROLL_PEM).read_text(encoding="utf-8")
        + (d / ENROLL_KEY).read_text(encoding="utf-8"),
        encoding="utf-8",
    )


def ca_pem_text() -> str:
    ensure_ca()
    return ca_pem_path().read_text(encoding="utf-8")


def bootstrap_bundle_text() -> str:
    """Один файл для агента: корень УЦ + служебная пара для Enroll."""
    ensure_ca()
    d = certs_dir()
    return (
        "# Alyvion trust bundle: CA + служебный сертификат зачисления\n"
        + (d / CA_PEM).read_text(encoding="utf-8")
        + (d / ENROLL_PEM).read_text(encoding="utf-8")
        + (d / ENROLL_KEY).read_text(encoding="utf-8")
    )


def grpc_server_credentials():
    """Учётные данные gRPC: сервер + обязательный клиентский сертификат.

    grpcio не умеет необязательный клиентский сертификат. Зачисление
    предъявляет служебный сертификат из файла alyvion-ca.pem, постоянный
    канал — сертификат узла.
    """
    import grpc

    ensure_ca()
    key_path, cert_path = server_paths()
    return grpc.ssl_server_credentials(
        [(key_path.read_bytes(), cert_path.read_bytes())],
        root_certificates=ca_pem_path().read_bytes(),
        require_client_auth=True,
    )
