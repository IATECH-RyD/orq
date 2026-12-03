"""The protocol's known answers (docs/protocolo-rc-vectores.json).

The phone's client and the Android app check themselves against the same file, so the three
implementations of section 2 of the protocol cannot drift apart. ``ORQ_WRITE_VECTORS=1`` writes it again.
"""

from __future__ import annotations

import io
import json
import os
from pathlib import Path

from orq.rc import seal
from orq.rc.devices import auth_hash, derive, signature
from orq.rc.seal import Boot, House, b64u

FILE = Path(__file__).resolve().parents[1] / "docs" / "protocolo-rc-vectores.json"


def build() -> dict:
    secret = bytes(range(32))
    pc, dev, sid = "9f2c41aa07b3", "a1b2c3d4e5f6", "9f2c41aa07b3-5e1d0c77"
    auth, key = derive(secret)
    own = seal.device_key(secret)
    house = House(kid="5e1d0c77", key=bytes(range(32, 64)))
    boot = Boot(house, "0f1e2d3c4b5a6978")
    snapshot = {"t": "snapshot", "v": 2, "project": {"name": "reservas"}, "notice": "12:03  T-012 te espera ñ"}
    notice = {"t": "notice", "id": "awaiting-T-012-1764300000", "event": "awaiting", "title": "T-012 te espera",
              "text": "aprobado por el revisor", "ticket": "T-012"}
    first, second = boot.envelope(sid, snapshot), boot.envelope(sid, notice)
    n = 1764300123456
    order = '{"op":"say","text":"hola, Maestro: ¿cómo va T-012?"}'
    aad = f"orq-rc-2 order\n{sid}\n{dev}\n{n}"
    body = seal.seal(own, order.encode("utf-8"), aad, nonce=bytes(range(100, 112)))
    wrap_aad = f"orq-rc-2 wrap\n{pc}\n{dev}\n{house.kid}"
    card = {"name": "PC de escritorio", "project": "reservas"}
    card_text = json.dumps(card, ensure_ascii=False)
    salt = bytes(range(200, 216))
    return {
        "about": "Respuestas conocidas del protocolo de orq rc, versión 2 (docs/protocolo-rc.md, §2, §5, §6, §10). "
                 "Las escribe tests/test_rc_vectors.py; el cliente web y la app de Android se comprueban contra ellas.",
        "pairing": {"secret": b64u(secret), "pc": pc, "dev": dev, "sid": sid,
                    "A": auth, "A_sha256": auth_hash(auth), "K_hex": key.hex(), "E_hex": own.hex()},
        "house": {"kid": house.kid, "MK_hex": house.key.hex(),
                  "wrap": {"nonce_hex": bytes(range(80, 92)).hex(), "aad": wrap_aad,
                           "sealed": seal.seal(own, house.key, wrap_aad, nonce=bytes(range(80, 92)))}},
        "boot": {"id": boot.id, "k": boot.k, "CK_hex": seal.label(house.key, f"orq-rc-2 boot\n{boot.id}").hex(),
                 "aad": f"orq-rc-2 msg\n{sid}\n{boot.k}",
                 "envelopes": [{"counter": 1, "clear": snapshot, "envelope": first},
                               {"counter": 2, "clear": notice, "envelope": second}]},
        "order": {"n": n, "clear": order, "nonce_hex": bytes(range(100, 112)).hex(), "aad": aad, "body": body,
                  "sig": signature(key, sid, dev, n, body)},
        "card": {"clear": card_text, "key_hex": seal.label(house.key, "orq-rc-2 card").hex(), "aad": f"orq-rc-2 card\n{sid}",
                 "nonce_hex": bytes(range(120, 132)).hex(),
                 "sealed": seal.seal(seal.label(house.key, "orq-rc-2 card"), card_text.encode("utf-8"), f"orq-rc-2 card\n{sid}",
                                     nonce=bytes(range(120, 132)))},
        "files": [{"clear_b64u": b64u(data), "salt_hex": salt.hex(),
                   "key_hex": seal.label(house.key, f"orq-rc-2 file\n{salt.hex()}").hex(),
                   "sealed_b64u": b64u(b"".join(house.seal_file(io.BytesIO(data), len(data), salt=salt)))}
                  for data in (b"", "# Informe\n\nTodo bien: ñ ✓\n".encode("utf-8"))],
        "door_app": {"rp": "orq.ejemplo.net", "challenge": "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8",
                     "signed_register": "orq-door-1\nregister\norq.ejemplo.net\nAAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8",
                     "signed_assert": "orq-door-1\nassert\norq.ejemplo.net\nAAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8"},
    }


def test_the_known_answers_of_the_protocol_are_the_ones_this_code_gives():
    built = json.loads(json.dumps(build(), ensure_ascii=False))
    if os.environ.get("ORQ_WRITE_VECTORS"):
        FILE.write_text(json.dumps(built, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
    assert json.loads(FILE.read_text(encoding="utf-8")) == built
    # and they open: a phone holding the secret gets the house key, and with it everything else
    house = House(kid=built["house"]["kid"], key=seal.unseal(bytes.fromhex(built["pairing"]["E_hex"]),
                                                             built["house"]["wrap"]["sealed"], built["house"]["wrap"]["aad"]))
    for item in built["boot"]["envelopes"]:
        assert seal.open_envelope(house, built["pairing"]["sid"], item["envelope"]) == item["clear"]
    assert seal.unseal(bytes.fromhex(built["pairing"]["E_hex"]), built["order"]["body"], built["order"]["aad"]).decode() == built["order"]["clear"]
    for item in built["files"]:
        assert house.open_file(seal.unb64u(item["sealed_b64u"])) == seal.unb64u(item["clear_b64u"])
