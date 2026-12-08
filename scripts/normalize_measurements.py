"""Audit legacy text measurements and optionally convert unambiguous fields."""
import argparse

from sqlalchemy import select

from backend.app.db import Activity, Attribute, Binding, Category, Product, SessionLocal
from backend.app.normalization import measured_unit, typed


def normalize_measurements(session, *, apply=False):
    definitions = list(session.scalars(select(Attribute).where(Attribute.dtype == 'string').order_by(Attribute.id)))
    fields = {attr.key: [] for attr in definitions}
    for product in session.scalars(select(Product)):
        for key, value in (product.attrs or {}).items():
            if key in fields and value is not None and value != '':
                fields[key].append((product, value))

    plan = []
    skipped = []
    for attr in definitions:
        values = fields[attr.key]
        if not values:
            continue
        units = {measured_unit(value) for _, value in values}
        if len(units) != 1 or None in units:
            if units - {None}:
                skipped.append(attr.name)
            continue
        unit = units.pop()
        converted = [(product, typed(value, 'number', unit)) for product, value in values]
        plan.append((attr, unit, converted))

    if apply:
        categories = {}
        products = {}
        for attr, unit, converted in plan:
            attr.dtype, attr.unit = 'number', unit
            for product, value in converted:
                product.attrs = {**product.attrs, attr.key: value}
                products[product.id] = product
            for binding in session.scalars(select(Binding).where(Binding.attribute_id == attr.id)):
                cat = session.get(Category, binding.category_id)
                if cat.id not in categories:
                    cat.schema_version += 1
                    categories[cat.id] = cat
                binding.schema_version = cat.schema_version
                session.add(Activity(message=f'{cat.name} · «{attr.name}» преобразовано в число ({unit})'))
        for product in products.values():
            if product.category_id in categories:
                product.schema_version = categories[product.category_id].schema_version
    return [(attr.name, unit, len(values)) for attr, unit, values in plan], skipped


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true', help='Записать изменения в каталог')
    args = parser.parse_args()
    with SessionLocal.begin() as session:
        plan, skipped = normalize_measurements(session, apply=args.apply)
        for name, unit, count in plan:
            print(f'{name} → число ({unit}), значений: {count}')
        for name in skipped:
            print(f'{name} → требуется проверка единиц или значений')
        print('Изменения записаны' if args.apply else 'Предварительная проверка без записи')
