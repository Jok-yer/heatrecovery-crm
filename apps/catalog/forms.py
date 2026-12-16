"""Catalog forms. The feed URL holds an access key, so it is write-only like Stage 1 secrets."""

from urllib.parse import urlsplit

from django import forms

from apps.entities.forms import INPUT_CLASS, SecretAccountForm

from .models import CatalogSettings, Product


class CatalogSettingsForm(SecretAccountForm):
    hidden_attr = "feed_url"
    hidden_label = "Посилання на YML-фід"
    hidden_required_error = "Вставте посилання на фід (з кабінету foks.biz)."

    class Meta:
        model = CatalogSettings
        fields = ("auto_import_enabled",)

    def clean_secret(self):
        value = super().clean_secret()
        if not value:
            return value
        value = value.replace("&amp;", "&")  # pasted from an HTML page
        parts = urlsplit(value)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise forms.ValidationError("Потрібне повне посилання, що починається з https://")
        return value

    def clean(self):
        cleaned = super().clean()
        has_url = bool(cleaned.get("secret")) or (
            self.has_stored_secret and not cleaned.get("clear_secret")
        )
        if cleaned.get("auto_import_enabled") and not has_url:
            self.add_error("auto_import_enabled", "Спершу збережіть посилання на фід.")
        return cleaned


class CostUploadForm(forms.Form):
    file = forms.FileField(label="Файл .xlsx або .csv")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["file"].widget.attrs.update({"accept": ".xlsx,.csv", "class": INPUT_CLASS})


class CommaDecimalField(forms.DecimalField):
    """Accepts «1 234,50» as well as «1234.50»."""

    def to_python(self, value):
        if isinstance(value, str):
            value = value.replace("\u00a0", "").replace(" ", "").replace(",", ".")
        return super().to_python(value)


class ProductCostForm(forms.ModelForm):
    cost = CommaDecimalField(
        label="Собівартість, грн", min_value=0, max_digits=12, decimal_places=2, required=False
    )

    class Meta:
        model = Product
        fields = ("cost",)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["cost"].widget.attrs["class"] = INPUT_CLASS
