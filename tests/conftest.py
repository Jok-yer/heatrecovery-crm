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
