# Фікстури каталогу

- `foks_shape.xml` — форма реального фіду foks.biz: DOCTYPE із `SYSTEM "shops.dtd"`, плоскі категорії з
  одинарними лапками й `rz_id`, `article` (не унікальний), `price_old`, `price_promo`, CDATA з `&nbsp;`.
- `generic.xml` — типовий YML: вкладені категорії, `vendorCode`, `oldprice`, коми в цінах, кілька `picture`,
  `param`, невідомі теги, товар без артикула, `typePrefix/model`, товар без ціни, дубль id.
- `cp1251.xml` — той самий вміст у windows-1251.
- `billion_laughs.xml`, `xxe.xml` — шкідливі файли, мають відхилятися. `html_page.html`, `no_offers.xml` — не фід.

Усі дані синтетичні (без реального ключа доступу).
