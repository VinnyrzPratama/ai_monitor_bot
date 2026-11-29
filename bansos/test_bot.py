#!/usr/bin/env python3
"""Self-test cepat untuk Bansos Token Bot (tanpa jaringan)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from bansos_token_bot import BansosTokenBot, TokenParser

CONTOH = [
    # (teks, token_harapan, kwh_harapan, nominal_harapan, meter_harapan)
    (
        "TOKEN LISTRIK ANDA: 1234-5678-9012-3456-7890\nIDPEL: 12345678901\nRp 50.000\n50 kWh\nTarif R1M",
        "12345678901234567890", 50.0, 50000, "12345678901",
    ),
    (
        "Token listrik: 98765432109876543210 kWh 100 Rp100.000",
        "98765432109876543210", 100.0, 100000, None,
    ),
    (
        "Token: 1234 5678 9012 3456 7890 | kWh 33,7 | Nominal: Rp 50000 | ID 12345678901",
        "12345678901234567890", 33.7, 50000, "12345678901",
    ),
    (
        "PULSA TOKEN: 1111-2222-3333-4444-5555 nominal Rp50.000,00",
        "11112222333344445555", None, 50000, None,
    ),
    (
        "kWh 47,9 Rp 49.000 token 5555-4444-3333-2222-1111",
        "55554444333322221111", 47.9, 49000, None,
    ),
]

def main() -> int:
    gagal = 0
    for i, (teks, tok, kwh, nom, meter) in enumerate(CONTOH, 1):
        p = TokenParser.parse(teks)
        if p is None:
            print(f"[{i}] GAGAL: tidak ter-parse")
            gagal += 1
            continue
        ok = True
        if p["token"] != tok:
            ok = False
        if kwh is not None and p["kwh"] != kwh:
            ok = False
        if nom is not None and p["nominal"] != nom:
            ok = False
        if meter is not None and p["meter_id"] != meter:
            ok = False
        status = "OK" if ok else "GAGAL"
        print(f"[{i}] {status}: token={p['token']} kwh={p['kwh']} nominal={p['nominal']} meter={p['meter_id']}")
        if not ok:
            gagal += 1

    # pesan tanpa token harus None
    if TokenParser.parse("Halo, ini cuma chat biasa") is not None:
        print("GAGAL: pesan biasa harusnya None")
        gagal += 1
    else:
        print("[6] OK: pesan biasa -> None")

    # format token 4-4-4-4-4
    f = TokenParser.format_token("12345678901234567890")
    if f != "1234-5678-9012-3456-7890":
        print(f"GAGAL format: {f}")
        gagal += 1
    else:
        print("[7] OK: format token:", f)

    # pipeline DB: simpan -> riwayat -> total -> hapus
    bot = BansosTokenBot(token="test-token")
    p = TokenParser.parse(CONTOH[0][0])
    assert p is not None
    baru1 = bot._simpan(p, sumber="Tes")
    baru2 = bot._simpan(p, sumber="Tes ulang")  # duplikat
    if baru1 and not baru2:
        print("[8] OK: dedupe berfungsi (baru=True, duplikat=False)")
    else:
        print(f"[8] GAGAL dedupe: baru1={baru1} baru2={baru2}")
        gagal += 1
    n = bot._total()
    if n["jml"] == 1 and n["kwh"] == 50.0 and n["nominal"] == 50000:
        print("[9] OK: total ->", n)
    else:
        print("[9] GAGAL total:", n)
        gagal += 1
    r = bot._riwayat(5)
    if len(r) == 1 and r[0]["token"] == p["token"]:
        print("[10] OK: riwayat ->", r[0]["token"])
    else:
        print("[10] GAGAL riwayat:", r)
        gagal += 1
    fmt = bot._format_token(p)
    print("[11] Format pesan jadi:")
    print(fmt)
    if not bot._hapus(p["token"]):
        print("[12] GAGAL hapus")
        gagal += 1
    else:
        print("[12] OK: hapus berhasil")

    if gagal:
        print(f"\n{gagal} tes GAGAL.")
        return 1
    print("\nSemua tes lulus.")
    return 0

if __name__ == "__main__":
    sys.exit(main())