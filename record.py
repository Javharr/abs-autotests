"""Рекордер автотестов АБС (командная строка).

  python record.py --login              записать вход и сохранить сессию (один раз)
  python record.py "Создание платежа"   записать тест-кейс
  python record.py --list               список записей
  python record.py --accept "Создание платежа"   подтвердить запись после проверки
  python record.py --run "Создание платежа"      запустить запись

То же самое с кнопками: python ui.py
"""
from __future__ import annotations

import argparse
import sys

from recorder import service


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(description="Рекордер автотестов АБС")
    parser.add_argument("name", nargs="?", help="название тест-кейса")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--login", action="store_true", help="записать вход и сохранить сессию")
    group.add_argument("--list", action="store_true", help="показать записи")
    group.add_argument("--accept", action="store_true", help="подтвердить запись после проверки")
    group.add_argument("--run", action="store_true", help="запустить запись")
    args = parser.parse_args()

    try:
        if args.list:
            tests = service.list_tests()
            if not tests:
                print("Записей пока нет.")
            for item in tests:
                status = "готов" if item["status"] == "ready" else "НА ПРОВЕРКЕ"
                print(f"{status:12} {item['title']}  ({item['slug']}, полей данных: {item['keys']}, "
                      f"вариантов: {item['variants']})")
            return 0

        if args.login:
            print("Откроется браузер. Войди в систему и закрой браузер.")
            service.record_login()
            print("Сессия сохранена.")
            return 0

        if not args.name:
            parser.print_help()
            return 1

        if args.accept:
            done = service.accept(args.name)
            print(f"Готово: {done['file']}")
        elif args.run:
            done = service.run_test(args.name)
            print(done["output"])
            print("ПРОШЁЛ" if done["passed"] else "УПАЛ")
            return 0 if done["passed"] else 1
        else:
            print("Откроется браузер. Пройди тест-кейс и закрой браузер.")
            report(service.record(args.name))
        return 0
    except service.RecorderError as err:
        print(f"\n{err}", file=sys.stderr)
        return 2


def report(done: dict) -> None:
    print(f"\nВынесено значений в данные: {len(done['keys'])}")
    if done["status"] == "ready":
        print(f"Запись чистая, сохранена в проект: {done['file']}")
        return
    print("\nЗапись НЕ попала в проект: в ней могли остаться реальные данные.")
    print(f"Файл лежит в папке секретов: {done['file']}")
    print("Посмотри эти места (и не отправляй этот вывод никому - в нём могут быть данные):\n")
    for line in done["warnings"]:
        print("  " + line)
    print(f'\nИсправь файл (или убедись, что всё в порядке) и выполни:\n'
          f'  python record.py --accept "{done["slug"]}"')


if __name__ == "__main__":
    raise SystemExit(main())
