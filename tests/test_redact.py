"""What orq keeps of a tool's output never carries a credential, and ordinary output is left as it was."""

from __future__ import annotations

import pytest

from orq.core.events import redact


@pytest.mark.parametrize("line, expected", [
    ("Unity.exe -batchmode -accessToken eyJhbGciOi.abc.def -projectPath C:/x",
     "Unity.exe -batchmode -accessToken <oculto> -projectPath C:/x"),
    ('run -password "my secret pass" --verbose', "run -password <oculto> --verbose"),
    ('{"accessToken": "s3cr3t-value", "ok": true}', '{"accessToken": "<oculto>", "ok": true}'),
    ('{"token": "abc"}', '{"token": "<oculto>"}'),
    ("Authorization: Bearer abcdefghijklmnop1234", "Authorization: Bearer <oculto>"),
    ("Authorization: Basic dXNlcjpwYXNz", "Authorization: Basic <oculto>"),
    ("api_key = sk-123456", "api_key = <oculto>"),
    ("GITHUB_TOKEN=ghp_abcdefghijklmnopqrstuvwxyz0123", "GITHUB_TOKEN=<oculto>"),
    ("clonando con ghp_abcdefghijklmnopqrstuvwxyz0123 ...", "clonando con <oculto> ..."),
    ("AWS_SECRET_ACCESS_KEY=wJalrXUtnFEMIK7MDENGbPxRfiCYEXAMPLEKEY", "AWS_SECRET_ACCESS_KEY=<oculto>"),
    ("id AKIAIOSFODNN7EXAMPLE en uso", "id <oculto> en uso"),
    ("SECRET_KEY = 'django-insecure-zz'", "SECRET_KEY = '<oculto>'"),
    ("git clone https://usuario:ghs_x1y2z3@github.com/a/b.git", "git clone https://usuario:<oculto>@github.com/a/b.git"),
])
def test_credentials_are_hidden(line, expected):
    assert redact(line) == expected


def test_a_private_key_is_hidden_whole():
    text = "antes\n-----BEGIN RSA PRIVATE KEY-----\nMIIEow\nIBAAKC\n-----END RSA PRIVATE KEY-----\ndespués"
    assert redact(text) == "antes\n<clave privada oculta>\ndespués"


@pytest.mark.parametrize("ordinary", [
    "error CS0103: The name token does not exist",
    "tests: 2242 passed",
    "git log --oneline -3",
    "feat(auth): rota el token de sesión cada 15 min",
    'let api_key = env::var("KEY")',
    "assert user.password == expected",
    "password: string",
    "input_tokens: 123456789  output_tokens=98765432",
    "Basic authentication required for this endpoint",
    "https://github.com/ejemplo/proyecto.git",
    "token = None",
])
def test_ordinary_output_is_left_alone(ordinary):
    assert redact(ordinary) == ordinary
