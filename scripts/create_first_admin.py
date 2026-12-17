"""Create the first administrator: python -m scripts.create_first_admin."""

from getpass import getpass

from pydantic import ValidationError
from sqlalchemy import func, select, text
from sqlalchemy.exc import SQLAlchemyError

from app.core.security import hash_password
from app.db.session import SessionLocal
from app.models import User, UserRole
from app.schemas.auth import RegisterRequest


def main() -> None:
    print("Cadastro do primeiro administrador")
    data = {
        "name": input("Nome completo: ").strip(),
        "email": input("E-mail: ").strip().lower(),
        "cpf_cnpj": input("CPF ou CNPJ: ").strip(),
        "phone": input("Telefone: ").strip(),
        "password": getpass("Senha (mínimo 8 caracteres): "),
    }
    if data["password"] != getpass("Confirme a senha: "):
        raise SystemExit("As senhas não coincidem; nenhuma conta foi criada.")
    try:
        payload = RegisterRequest(**data)
    except ValidationError as exc:
        for error in exc.errors(include_input=False, include_url=False):
            print(f"{'.'.join(map(str, error['loc']))}: {error['msg']}")
        raise SystemExit("Dados inválidos; nenhuma conta foi criada.") from None

    try:
        with SessionLocal.begin() as db:
            # Serialize concurrent bootstrap attempts in PostgreSQL.
            db.execute(text("SELECT pg_advisory_xact_lock(782193451)"))
            if db.scalar(select(User.id).where(User.role == UserRole.ADMIN).limit(1)):
                raise SystemExit("Já existe um administrador; nenhuma conta foi criada.")
            if db.scalar(select(User.id).where(func.lower(func.btrim(User.email)) == str(payload.email).lower())):
                raise SystemExit("Já existe uma conta com esse e-mail; nenhuma conta foi alterada.")
            if db.scalar(select(User.id).where(func.regexp_replace(User.cpf_cnpj, '[^0-9]', '', 'g') == payload.cpf_cnpj)):
                raise SystemExit("CPF ou CNPJ já cadastrado; nenhuma conta foi criada.")
            db.add(
                User(
                    name=payload.name,
                    email=str(payload.email).lower(),
                    cpf_cnpj=payload.cpf_cnpj,
                    phone=payload.phone,
                    password_hash=hash_password(payload.password),
                    role=UserRole.ADMIN,
                    is_active=True,
                    is_primary_admin=True,
                )
            )
    except SQLAlchemyError:
        raise SystemExit("Erro ao acessar o banco. Confira a conexão e execute as migrações.") from None
    print(f"Administrador criado: {payload.email}")


if __name__ == "__main__":
    main()
