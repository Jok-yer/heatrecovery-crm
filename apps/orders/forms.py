from django import forms

from apps.entities.forms import StyledFormMixin

from .models import Customer
from .phones import normalize_phone


class CustomerForm(StyledFormMixin, forms.ModelForm):
    phone = forms.CharField(label="Телефон", max_length=32, help_text="Напр. 067 123 45 67")

    class Meta:
        model = Customer
        fields = ("full_name", "phone", "email", "comment")
        widgets = {"comment": forms.Textarea(attrs={"rows": 3})}

    def clean_phone(self):
        phone = normalize_phone(self.cleaned_data["phone"])
        clash = Customer.objects.filter(phone=phone).exclude(pk=self.instance.pk).first()
        if clash is not None:
            raise forms.ValidationError("Клієнт із таким телефоном уже є.")
        return phone

    def clean_email(self):
        return self.cleaned_data.get("email", "").strip().lower()
