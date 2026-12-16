"""Forms for legal entities and their accounts.

Secrets are write-only: the secret input is a plain (non-model) field rendered with
``PasswordInput(render_value=False)`` and no initial value, so neither a GET nor a re-rendered
invalid POST ever puts the stored value (or a mask of it) into the HTML. An empty secret input
means «keep the existing one»; clearing needs the explicit checkbox.
"""

from django import forms

from .models import KasaAccount, LegalEntity, NovaPoshtaAccount
from .validators import normalize_code, normalize_iban, normalize_phone

INPUT_CLASS = "mt-1 block w-full rounded border border-slate-300 px-2 py-1"
CHECKBOX_CLASS = "mr-2 rounded border-slate-300"
SECRET_MAX_LENGTH = 512


class StyledFormMixin:
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            css = CHECKBOX_CLASS if isinstance(field.widget, forms.CheckboxInput) else INPUT_CLASS
            field.widget.attrs.setdefault("class", css)


def _secret_field(label: str) -> forms.CharField:
    return forms.CharField(
        label=label,
        required=False,
        max_length=SECRET_MAX_LENGTH,
        strip=True,
        widget=forms.PasswordInput(
            render_value=False, attrs={"autocomplete": "new-password", "spellcheck": "false"}
        ),
    )


class LegalEntityForm(StyledFormMixin, forms.ModelForm):
    # Wider than the model columns: spaces are allowed on input and removed in clean_*().
    edrpou_or_rnokpp = forms.CharField(
        label="ЄДРПОУ / РНОКПП",
        max_length=20,
        help_text=LegalEntity._meta.get_field("edrpou_or_rnokpp").help_text,
    )
    iban = forms.CharField(
        label="IBAN", max_length=40, help_text="UA і 27 цифр, можна з пробілами."
    )

    class Meta:
        model = LegalEntity
        fields = (
            "type",
            "name",
            "edrpou_or_rnokpp",
            "vat_payer",
            "fop_group",
            "iban",
            "address",
            "signer",
            "is_default",
            "active",
        )
        widgets = {"address": forms.Textarea(attrs={"rows": 2})}

    def clean_edrpou_or_rnokpp(self):
        return normalize_code(self.cleaned_data.get("edrpou_or_rnokpp", ""))

    def clean_iban(self):
        return normalize_iban(self.cleaned_data.get("iban", ""))


class SecretAccountForm(StyledFormMixin, forms.ModelForm):
    """Base for account forms with one write-only secret (``hidden_attr`` on the model)."""

    hidden_attr: str = ""
    hidden_label: str = ""
    hidden_required_error: str = ""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["secret"] = _secret_field(self.hidden_label)
        self.fields["clear_secret"] = forms.BooleanField(
            label="Видалити збережене значення", required=False
        )
        for name in ("secret", "clear_secret"):
            css = CHECKBOX_CLASS if name == "clear_secret" else INPUT_CLASS
            self.fields[name].widget.attrs.setdefault("class", css)

    @property
    def has_stored_secret(self) -> bool:
        return bool(getattr(self.instance, self.hidden_attr, ""))

    def clean_secret(self):
        value = self.cleaned_data.get("secret", "")
        if value and any(ch.isspace() for ch in value):
            raise forms.ValidationError("Значення не повинно містити пробілів чи переносів рядка.")
        return value

    def clean(self):
        cleaned = super().clean()
        secret, clear = cleaned.get("secret"), cleaned.get("clear_secret")
        if secret and clear:
            raise forms.ValidationError(
                "Оберіть одне: ввести нове значення або видалити збережене."
            )
        if not secret and not clear and not self.has_stored_secret:
            self.add_error("secret", self.hidden_required_error)
        return cleaned

    def save(self, commit=True):
        instance = super().save(commit=False)
        secret, clear = self.cleaned_data.get("secret"), self.cleaned_data.get("clear_secret")
        if secret:
            getattr(instance, f"set_{self.hidden_attr}")(secret)
        elif clear:
            getattr(instance, f"clear_{self.hidden_attr}")()
        if commit:
            instance.save()
        return instance


class KasaAccountForm(SecretAccountForm):
    hidden_attr = "token"
    hidden_label = "Токен каси"
    hidden_required_error = "Вставте токен каси з кабінету Вчасно.Каса."

    class Meta:
        model = KasaAccount
        fields = ("cash_register_id", "auto_open_shift", "test_mode")

    def clean_cash_register_id(self):
        return normalize_code(self.cleaned_data.get("cash_register_id", ""))


class NovaPoshtaAccountForm(SecretAccountForm):
    sender_phone = forms.CharField(
        label="Телефон відправника", required=False, max_length=20, help_text="380XXXXXXXXX"
    )
    hidden_attr = "api_key"
    hidden_label = "API-ключ Нової пошти"
    hidden_required_error = "Вставте API-ключ з кабінету Нової пошти."

    class Meta:
        model = NovaPoshtaAccount
        fields = ("sender_ref", "sender_contact_ref", "sender_address_ref", "sender_phone")
        help_texts = {
            "sender_ref": "Зручніше обрати зі списку після «Перевірити підключення».",
            "sender_contact_ref": "Поки що вводиться вручну (Ref контактної особи відправника).",
            "sender_address_ref": "Поки що вводиться вручну (Ref адреси відправника).",
        }

    def clean_sender_phone(self):
        value = self.cleaned_data.get("sender_phone", "")
        return normalize_phone(value) if value else ""

    def clean_sender_ref(self):
        return (self.cleaned_data.get("sender_ref") or "").strip()

    def clean_sender_contact_ref(self):
        return (self.cleaned_data.get("sender_contact_ref") or "").strip()

    def clean_sender_address_ref(self):
        return (self.cleaned_data.get("sender_address_ref") or "").strip()

    def save(self, commit=True):
        if "sender_ref" in self.changed_data:
            senders = {s["ref"]: s for s in self.instance.senders_from_check}
            match = senders.get(self.cleaned_data.get("sender_ref"))
            self.instance.sender_description = match["description"][:255] if match else ""
        return super().save(commit=commit)
