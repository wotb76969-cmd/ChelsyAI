"""Synthetic structures for renderer tests only, never imported by the Host."""

import json


def fixture(prompt, instructions="", memory=None):
    return json.dumps(
        dict(
            title="План запуска",
            sections=[dict(heading=f"Этап {i}", paragraphs=[prompt]) for i in range(3)],
            slides=[dict(title=f"Этап {i}", bullets=[prompt], notes="Обсудить сроки") for i in range(8)],
            tables=[dict(headers=["Статья", "Сумма"], rows=[["Аренда", 120], ["Материалы", 35]])],
        ),
        ensure_ascii=False,
    )
