"""Provisiona um usuário admin.

A senha NUNCA é aceita como argumento de linha de comando (ficaria no
histórico do shell e visível na lista de processos). Fontes aceitas, em ordem:

1. ``--password-stdin``: lê a senha da primeira linha da entrada padrão
   (para automação, ex.: ``secret-tool lookup ... | python -m scripts.create_admin ... --password-stdin``).
2. Variável de ambiente ``ADMIN_PASSWORD`` (injetada por um gerenciador de segredos).
3. Prompt interativo oculto (``getpass``) com confirmação.

Uso interativo:
    python -m scripts.create_admin --name "Admin" --email admin@loja.com \\
        --cpf-cnpj 12345678000199 --phone 11988887777
"""

import argparse
from datetime import UTC, datetime
from getpass import getpass
import os
from pathlib import Path
import sys

# Garante a raiz do repositório no sys.path ao rodar `python scripts/create_admin.py`.
ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from pydantic import ValidationError  # noqa: E402
from sqlalchemy import func, select  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.core.security import hash_password  # noqa: E402
from app.db.session import SessionLocal  # noqa: E402
from app.models.user import User, UserRole  # noqa: E402
from app.schemas.auth import RegisterRequest  # noqa: E402


class PasswordInputError(Exception):
    pass


def create_admin_user(
    db: Session,
    *,
    name: str,
    email: str,
    password: str,
    cpf_cnpj: str,
    phone: str,
    is_primary_admin: bool = True,
) -> User:
    normalized_email = email.strip().lower()
    existing = db.scalar(select(User).where(func.lower(func.btrim(User.email)) == normalized_email))
    if existing is not None:
        raise ValueError(f"User with email '{normalized_email}' already exists.")

    document = RegisterRequest(name=name, email=email, password=password, cpf_cnpj=cpf_cnpj, phone=phone).cpf_cnpj
    if db.scalar(select(User.id).where(func.regexp_replace(User.cpf_cnpj, '[^0-9]', '', 'g') == document)):
        raise ValueError("CPF ou CNPJ já cadastrado.")

    admin = User(
        name=name.strip(),
        email=normalized_email,
        password_hash=hash_password(password),
        cpf_cnpj=document,
        phone=phone.strip(),
        role=UserRole.ADMIN,
        is_active=True,
        is_primary_admin=is_primary_admin,
        email_verified_at=datetime.now(UTC),
    )
    db.add(admin)
    db.commit()
    db.refresh(admin)
    return admin


def read_password(*, from_stdin: bool) -> str:
    if from_stdin:
        password = sys.stdin.readline().rstrip("\r\n")
        if not password:
            raise PasswordInputError("Nenhuma senha recebida via stdin.")
        return password

    env_password = os.environ.get("ADMIN_PASSWORD")
    if env_password:
        return env_password

    if not sys.stdin.isatty():
        raise PasswordInputError(
            "Sem terminal interativo: use --password-stdin ou a variável ADMIN_PASSWORD."
        )

    password = getpass("Senha do admin (mínimo 8 caracteres): ")
    if password != getpass("Confirme a senha: "):
        raise PasswordInputError("As senhas não coincidem.")
    return password


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Provisiona um usuário admin no PostgreSQL (senha via prompt oculto, stdin ou ADMIN_PASSWORD)."
    )
    parser.add_argument("--name", default=os.getenv("ADMIN_NAME"))
    parser.add_argument("--email", default=os.getenv("ADMIN_EMAIL"))
    parser.add_argument("--cpf-cnpj", dest="cpf_cnpj", default=os.getenv("ADMIN_CPF_CNPJ"))
    parser.add_argument("--phone", default=os.getenv("ADMIN_PHONE"))
    parser.add_argument(
        "--password-stdin",
        action="store_true",
        help="Lê a senha da primeira linha da entrada padrão.",
    )
    args = parser.parse_args(argv)

    missing = [f for f in ("name", "email", "cpf_cnpj", "phone") if not getattr(args, f)]
    if missing:
        parser.error(
            "Campos obrigatórios ausentes (use flags ou variáveis ADMIN_*): " + ", ".join(missing)
        )
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    try:
        password = read_password(from_stdin=args.password_stdin)
    except PasswordInputError as exc:
        print(f"Erro: {exc} Nenhuma conta foi criada.", file=sys.stderr)
        return 1

    # Mesmas regras de validação do cadastro público (inclui senha mínima de 8).
    try:
        payload = RegisterRequest(
            name=args.name,
            email=args.email,
            password=password,
            cpf_cnpj=args.cpf_cnpj,
            phone=args.phone,
        )
    except ValidationError as exc:
        for error in exc.errors(include_input=False, include_url=False):
            print(f"{'.'.join(map(str, error['loc']))}: {error['msg']}", file=sys.stderr)
        print("Dados inválidos; nenhuma conta foi criada.", file=sys.stderr)
        return 1

    db = SessionLocal()
    try:
        admin = create_admin_user(
            db,
            name=payload.name,
            email=str(payload.email),
            password=payload.password,
            cpf_cnpj=payload.cpf_cnpj,
            phone=payload.phone,
        )
        print(f"Admin criado: id={admin.id} email={admin.email} role={admin.role.value}")
        return 0
    except ValueError as exc:
        print(f"Erro: {exc}", file=sys.stderr)
        return 1
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
