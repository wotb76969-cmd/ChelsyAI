"""Local interactive provisioning, no passwords in CLI/history."""

import getpass
import os

import core
from auth import ensure_bootstrap_admins


def main():
    emails = [input(f"Email {i}: ") for i in (1, 2)]
    os.environ["CHELSY_ADMIN_EMAILS"] = ",".join(emails)
    try:
        for i in (1, 2):
            os.environ[f"CHELSY_ADMIN_PASSWORD_{i}"] = getpass.getpass(f"Пароль {i}: ")
        with core.db() as c:
            print("Создано администраторов:", len(ensure_bootstrap_admins(c)))
    finally:
        for i in (1, 2):
            os.environ.pop(f"CHELSY_ADMIN_PASSWORD_{i}", None)


if __name__ == "__main__":
    main()
