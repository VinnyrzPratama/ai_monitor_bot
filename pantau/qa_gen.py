#!/usr/bin/env python3
"""
Q&A Generator - Tanya jawab dari data riwayat model OpenRouter.

Membaca qa_riwayat.json (output cek.py) dan menghasilkan daftar pertanyaan/ jawaban
berdasarkan data yang tersedia.

Output: teks format untuk dimasukkan ke notifikasi, atau simpan ke file.
"""

import json
import os
import sys
from collections import Counter

HERE = os.path.dirname(os.path.abspath(__file__))
QA_FILE = os.path.join(HERE, "qa_riwayat.json")
HISTORY_FILE = os.path.join(HERE, "riwayat.json")


def load_qa():
    if not os.path.exists(QA_FILE):
        return []
    try:
        with open(QA_FILE) as f:
            return json.load(f)
    except Exception:
        return []


def load_history():
    if not os.path.exists(HISTORY_FILE):
        return {}
    try:
        with open(HISTORY_FILE) as f:
            return json.load(f)
    except Exception:
        return {}


def generate_qa(qa_list):
    """Hasilkan Q&A dari data riwayat."""
    if not qa_list:
        return "Tidak ada data untuk dibuat Q&A.\n"

    questions = []

    # 1. Berapa model yang berbayar vs gratis?
    paid = [q for q in qa_list if q.get("status") == "paid"]
    free = [q for q in qa_list if q.get("status") == "gratis"]
    questions.append(
        f"Q: Berapa banyak model berbayar dan gratis?\n"
        f"A: {len(paid)} berbayar, {len(free)} gratis.\n"
    )

    # 2. Model dengan harga prompt paling mahal (per juta token)
    paid_with_price = [q for q in paid if q.get("prompt_per_million") not in (None, "0")]
    if paid_with_price:
        most_expensive = max(paid_with_price, key=lambda q: float(q.get("prompt_per_million") or 0))
        questions.append(
            f"Q: Model dengan harga prompt per juta token tertinggi?\n"
            f"A: {most_expensive.get('model')} "
            f"(prompt {most_expensive.get('prompt_per_million')} / juta token).\n"
        )

    # 3. Model dengan harga completion paling mahal
    if paid_with_price:
        most_comp = max(paid_with_price, key=lambda q: float(q.get("completion_per_million") or 0))
        questions.append(
            f"Q: Model dengan harga completion per juta token tertinggi?\n"
            f"A: {most_comp.get('model')} "
            f"(completion {most_comp.get('completion_per_million')} / juta token).\n"
        )

    # 4. Model yang harganya naik/ turun (masih lihat di data riwayat)
    # (delegasi ke skrip terpisah kalau banyak data)
    questions.append(
        "Q: Model apa saja yang harganya berubah dibanding hari ini?\n"
        "A: Lihat data riwayat (riwayat.json) untuk daftar detail perubahan.\n"
    )

    # 5. Model paling stabil (harga tetap, tidak naik/turun)
    stable = [q for q in qa_list if q.get("status") == "paid" and q.get("price_change_pct") is None]
    if stable:
        questions.append(
            f"Q: Model mana yang paling stabil (harga tidak berubah)?\n"
            f"A: Beberapa di antaranya: " + ", ".join(
                q.get("model") for q in stable[:5]
            ) + " ...\n"
        )

    # 6. Rata-rata harga (prompt & completion) antar model berbayar
    avg_prompts = []
    avg_completions = []
    for q in paid:
        try:
            p = float(q.get("prompt_per_million") or 0)
            c = float(q.get("completion_per_million") or 0)
            if p > 0 or c > 0:
                avg_prompts.append(p)
                avg_completions.append(c)
        except (TypeError, ValueError):
            continue
    if avg_prompts and avg_completions:
        avg_p = sum(avg_prompts) / len(avg_prompts)
        avg_c = sum(avg_completions) / len(avg_completions)
        questions.append(
            f"Q: Rata-rata harga per juta token (prompt & completion) model berbayar?\n"
            f"A: Prompt rata-rata {avg_p:.6f}, completion rata-rata {avg_c:.6f}.\n"
        )

    # 7. Model dengan harga completion terendah di antara berbayar
    if paid_with_price:
        cheapest = min(paid_with_price, key=lambda q: float(q.get("completion_per_million") or 0))
        questions.append(
            f"Q: Model dengan harga completion terendah (berbayar)?\n"
            f"A: {cheapest.get('model')} "
            f"(completion {cheapest.get('completion_per_million')} / juta token).\n"
        )

    return "\n".join(questions)


def main():
    qa_list = load_qa()
    result = generate_qa(qa_list)

    # Simpan ke file
    output_file = os.path.join(HERE, "qa_output.txt")
    with open(output_file, "w") as f:
        f.write(result)

    # Cetak ke stdout (agar bisa dipakai oleh ajak.sh)
    print(result)

    # Persiapan ringkasan singkat
    paid = [q for q in qa_list if q.get("status") == "paid"]
    free = [q for q in qa_list if q.get("status") == "gratis"]
    print(
        f"\n# RINGKASAN: {len(qa_list)} model | {len(paid)} paid | {len(free)} gratis",
        file=sys.stderr,
    )


if __name__ == "__main__":
    main()
