from __future__ import annotations

import argparse
from getpass import getpass

from email_validator import EmailNotValidError, validate_email
from sqlalchemy import func, select

from app.db.session import Base, SessionLocal, engine
from app.models import User
from app.services.auth import password_hash


def create_owner(email: str, display_name: str) -> None:
    Base.metadata.create_all(bind=engine)

    try:
        normalized_email = validate_email(
            email,
            check_deliverability=False,
        ).normalized.lower()
    except EmailNotValidError as exc:
        raise SystemExit(f"Invalid email address: {exc}")

    name = display_name.strip()
    if len(name) < 2 or len(name) > 100:
        raise SystemExit("Name must contain between 2 and 100 characters.")

    password = getpass("Create owner password (minimum 14 characters): ")
    confirmation = getpass("Confirm owner password: ")

    if password != confirmation:
        raise SystemExit("Passwords do not match.")

    if len(password) < 14 or len(password) > 128:
        raise SystemExit("Password must contain 14 to 128 characters.")

    with SessionLocal() as db:
        user_count = db.scalar(select(func.count()).select_from(User)) or 0

        if user_count:
            raise SystemExit(
                "Owner bootstrap is disabled because a user account already exists."
            )

        owner = User(
            email=normalized_email,
            display_name=name,
            role="owner",
            password_hash=password_hash.hash(password),
            is_active=True,
        )

        db.add(owner)
        db.commit()

    print(f"RINGO owner account created for {normalized_email}.")
    print("Sign in through the RINGO web application.")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="RINGO Scraper administration commands."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    owner_parser = subparsers.add_parser(
        "create-owner",
        help="Create the first and only owner account.",
    )
    owner_parser.add_argument("--email", required=True)
    owner_parser.add_argument("--name", required=True)

    args = parser.parse_args()

    if args.command == "create-owner":
        create_owner(args.email, args.name)


if __name__ == "__main__":
    main()
