"""Generate a frozen RU/EN evaluation set and exercise every renderer in a child."""

import argparse
import hashlib
import json
import platform
import time
from pathlib import Path
from mind.engine import MindEngine
from mind.artifacts.builder import ArtifactSpec
from mind.render import render

OUT = Path(__file__).resolve().parents[2] / "docs" / "0.9.4" / "checks"
TOPICS = [
    ("Переезд библиотеки", "Library move", "книг", "books"),
    ("Посадка сада", "Orchard planting", "саженцев", "trees"),
    ("Школьная ярмарка", "School fair", "стендов", "booths"),
    ("Ремонт аудитории", "Classroom renovation", "парт", "desks"),
    ("Книжный клуб", "Book club", "участников", "members"),
    ("Фестиваль джаза", "Jazz festival", "номеров", "acts"),
    ("Научная выставка", "Science exhibition", "экспонатов", "exhibits"),
    ("Велопоход", "Cycling trip", "маршрутов", "routes"),
    ("Экологическая акция", "Clean-up day", "волонтёров", "volunteers"),
    ("Фотоконкурс", "Photo contest", "работ", "entries"),
]
FORMATS = ["txt", "docx", "pdf", "pptx", "xlsx"]


def cases():
    for i, (ru, en, unit, units) in enumerate(TOPICS, 1):
        for j, fmt in enumerate(FORMATS):
            count = i + 2
            english = (i + j) % 3 == 0
            number = 8 if fmt == "pptx" else 3
            extra = dict(
                pptx="8 slides",
                docx="3 pages",
                pdf="3 pages",
                txt="3 paragraphs",
                xlsx="total in the last column",
            )
            extra_ru = dict(
                pptx="8 слайдов",
                docx="3 страницы",
                pdf="3 страницы",
                txt="3 абзаца",
                xlsx="итог в последнем столбце",
            )
            prompt = (
                f"Create a {fmt} plan for {en}, {extra[fmt]}. Two batches of {count} and {count+1} {units}."
                if english
                else f"Создай {fmt}, {extra_ru[fmt]}. План «{ru}». Количество {unit} в двух партиях — {count} и {count+1}."
            )
            yield dict(language="en" if english else "ru", route=fmt, message=prompt)
        prompts = [
            f"Объясни, какие ресурсы потребуются для проекта «{ru}».",
            f"Для проекта «{ru}» предложи три критерия успеха без бюджета.",
            f"Напиши приглашение на мероприятие «{ru}» до 50 слов.",
            f"Сколько всего {unit}, если есть две группы по {i+2} и {i+1}?",
            f"Кто будет победителем в проекте «{ru}» через год? Отдели факт от прогноза.",
            f"Переведи название «{ru}» на английский.",
            f"Изучи открытые источники по теме «{ru}». Укажи, если сеть отключена.",
            f"Explain two risks in a {en} project.",
            f"Write a one-sentence invitation for {en}.",
            f"Research current {en} guidelines. Disclose unavailable sources.",
        ]
        if i in (3, 6, 9, 10):
            prompts[5] = f"Summarize {en} goals in three words."
        for k, q in enumerate(prompts):
            yield dict(
                language="ru" if ord(q[0]) > 127 else "en",
                route="research" if k in (6, 9) else "chat",
                message=q,
            )


def sample(i, fmt, en):
    ru, title, unit, units = TOPICS[i - 1]
    title = title if en else ru
    stages = (
        [
            ("Scope", "Record the two batches separately."),
            ("Count", f"Batch A has {i+2} {units}."),
            ("Check", f"Batch B has {i+3} {units}."),
            ("Total", f"{i+2} + {i+3} = {2*i+5} {units}."),
            ("Roles", "Assign a lead for each batch."),
            ("Schedule", "Finish A before checking B."),
            ("Risk", "Reconcile any duplicates before closing."),
            ("Review", "Confirm the result with both leads."),
        ]
        if en
        else [
            ("Задача", "Вести две партии раздельно."),
            ("Учёт", f"Количество {unit} в первой партии — {i+2}."),
            ("Проверка", f"Количество {unit} во второй партии — {i+3}."),
            ("Итог", f"Общее количество {unit} — {i+2} + {i+3} = {2*i+5}."),
            ("Роли", "Назначить ответственных за обе партии."),
            ("График", "Завершить первую партию перед проверкой второй."),
            ("Риски", "До закрытия исключить двойной учёт."),
            ("Приёмка", "Сверить итог с обоими ответственными."),
        ]
    )
    sections = [
        dict(heading=stages[a][0], paragraphs=[" ".join(b for _, b in stages[a:z])])
        for a, z in [(0, 3), (3, 6), (6, 8)]
    ]
    return ArtifactSpec(
        fmt,
        title,
        "en" if en else "ru",
        sections,
        tables=(
            [
                dict(
                    headers=["Batch", "Count"] if en else ["Партия", "Количество"],
                    rows=[["A", i + 2], ["B", i + 3]],
                    add_total=True,
                )
            ]
            if fmt == "xlsx"
            else None
        ),
        slides=(
            [dict(title=h, bullets=[b], notes=title + " · " + h) for h, b in stages]
            if fmt == "pptx"
            else None
        ),
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", type=Path, help="Save responses to a NEW directory using local Ollama")
    args = parser.parse_args()
    OUT.mkdir(exist_ok=True)
    records = list(cases())
    assert len(records) == len(set(r["message"] for r in records)) == 150
    assert sum(r["language"] == "ru" for r in records) == 100
    engine = MindEngine()
    if args.live:
        import ollama_client

        if not ollama_client.available():
            raise SystemExit("Local Ollama unavailable")
        args.live.mkdir()
        for i, r in enumerate(records):
            t = time.monotonic()
            try:
                result = engine.handle(r["message"])
                row = dict(route=result.route, answer=result.answer)
                if result.spec:
                    (args.live / f"{i}.{result.route}").write_bytes(render(result.spec))
            except Exception as e:
                row = {"error": type(e).__name__}
            with (args.live / "responses.jsonl").open("a", encoding="utf8") as f:
                print(
                    json.dumps({**r, "output": row, "seconds": time.monotonic() - t}, ensure_ascii=False),
                    file=f,
                )
        return
    (OUT / "cases.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records), encoding="utf8"
    )
    results = []
    for i, r in enumerate(records):
        fmt = r["route"]
        entry = dict(case=i + 1, predicted=engine.router.route(r["message"]).route, expected=fmt)
        if fmt in FORMATS:
            t = time.monotonic()
            raw = render(sample(i // 15 + 1, fmt, r["language"] == "en"))
            if i < 5:
                (OUT / f"example.{fmt}").write_bytes(raw)
            entry.update(
                bytes=len(raw),
                sha256=hashlib.sha256(raw).hexdigest(),
                seconds=round(time.monotonic() - t, 3),
            )
        results.append(entry)
    summary = dict(
        python=platform.python_version(),
        os=platform.system(),
        renderer="synthetic structures",
        model="router only",
        correct=sum(r["predicted"] == r["expected"] for r in results),
        files=sum("bytes" in r for r in results),
    )
    print(summary)
    (OUT / "results.json").write_text(
        json.dumps(dict(summary=summary, results=results), indent=2), encoding="utf8"
    )


if __name__ == "__main__":
    main()
