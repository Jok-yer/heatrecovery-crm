import pytest
from django.contrib.auth import get_user_model

from apps.core.roles import Role

PASSWORD = "pass-12345-xyz"


def make_user(username: str, role: str = Role.MANAGER, **extra):
    return get_user_model().objects.create_user(
        username=username, password=PASSWORD, role=role, **extra
    )


@pytest.fixture(autouse=True)
def _fast_password_hasher(settings):
    # Test speed only; production keeps Django's default (PBKDF2).
    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]


@pytest.fixture
def user(db):
    return make_user("manager")


@pytest.fixture
def manager(db):
    return make_user("manager")


@pytest.fixture
def accountant(db):
    return make_user("accountant", Role.ACCOUNTANT)


@pytest.fixture
def owner(db):
    return make_user("owner", Role.OWNER)


@pytest.fixture
def users_by_role(owner, manager, accountant):
    return {Role.OWNER: owner, Role.MANAGER: manager, Role.ACCOUNTANT: accountant}


# --- Stage 1: legal entities, accounts, Celery ---------------------------------------------
# All codes and IBANs below are synthetic test values (valid format/checksum only).

import json  # noqa: E402
from pathlib import Path  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures"
KASA_TOKEN = "kasa-TEST-token-7f3a9c1e5b"
NP_API_KEY = "np-TEST-apikey-0d4e8b2a6c"
TOV_CODE = "11111118"
FOP_CODE = "2222222222"


def load_fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def make_iban(bban: str = "3052990000026007233566001") -> str:
    """Build a checksum-valid UA IBAN from a 25-digit BBAN (MFO 6 + account 19)."""
    assert len(bban) == 25 and bban.isdigit()
    check = 98 - int(bban + "301000") % 97  # "UA00" -> U=30, A=10, 00
    return f"UA{check:02d}{bban}"


def make_entity(**overrides):
    from apps.entities.models import LegalEntity

    values = {
        "type": LegalEntity.Type.TOV,
        "name": "ТОВ «Тест»",
        "edrpou_or_rnokpp": TOV_CODE,
        "vat_payer": True,
        "fop_group": None,
        "iban": make_iban(),
        "address": "м. Київ, вул. Тестова, 1",
        "signer": "Директор Тестовий Т. Т.",
    }
    values.update(overrides)
    entity = LegalEntity(**values)
    entity.full_clean()
    entity.save()
    return entity


@pytest.fixture
def tov(db):
    return make_entity()


@pytest.fixture
def fop(db):
    from apps.entities.models import LegalEntity

    return make_entity(
        type=LegalEntity.Type.FOP,
        name="ФОП Тестовий",
        edrpou_or_rnokpp=FOP_CODE,
        vat_payer=False,
        fop_group=3,
        iban=make_iban("3052990000026001234567890"),
    )


@pytest.fixture
def kasa_account(tov):
    from apps.entities.models import KasaAccount

    account = KasaAccount(legal_entity=tov, cash_register_id="4000000001", test_mode=False)
    account.set_token(KASA_TOKEN)
    account.save()
    return account


@pytest.fixture
def np_account(tov):
    from apps.entities.models import NovaPoshtaAccount

    account = NovaPoshtaAccount(legal_entity=tov)
    account.set_api_key(NP_API_KEY)
    account.save()
    return account


@pytest.fixture
def celery_eager():
    from config.celery import app

    app.conf.task_always_eager = True
    app.conf.task_eager_propagates = True
    try:
        yield app
    finally:
        app.conf.task_always_eager = False
        app.conf.task_eager_propagates = False


@pytest.fixture
def no_sleep(monkeypatch):
    """Retries without real pauses; records the requested delays."""
    import apps.integrations.http as http

    delays: list[float] = []
    monkeypatch.setattr(http, "_sleep", delays.append)
    return delays


# --- Stage 2: catalog ----------------------------------------------------------------------


def make_product(external_id="p1", **overrides):
    from apps.catalog.models import Product

    values = {"external_id": external_id, "name": f"Товар {external_id}", "price": "100.00"}
    values.update(overrides)
    return Product.objects.create(**values)
