from app.db.models import Product, ProductAlias
from app.db.session import session_scope
from app.services import inventory
from app.services.reconcile import load_catalog, match_name, search_products
from app.services.text import normalize, singular_variants


def test_normalize():
    assert normalize("Il Latte Intero!") == "latte intero"
    assert normalize("l'olio  d'oliva") == "olio d oliva"
    assert normalize("Latte p.s.") == "latte p s"


def test_singular_variants():
    assert "mozzarella" in singular_variants("mozzarelle")
    assert "pomodoro" in singular_variants("pomodori")
    assert "limone" in singular_variants("limoni")
    assert "albicocca" in singular_variants("albicocche")


def _catalog(*names, aliases=()):
    with session_scope() as s:
        for n in names:
            inventory.get_or_create_product(s, n, "Altro", "pz")
        s.flush()
        for alias, target in aliases:
            pid = s.query(Product).filter_by(name=target).one().id
            s.add(ProductAlias(alias=alias, product_id=pid))
    with session_scope() as s:
        return load_catalog(s)


def test_exact_and_plural(db):
    cat = _catalog("mozzarella", "latte intero")
    assert match_name("mozzarella", cat).kind == "sure"
    assert match_name("Mozzarelle", cat).kind == "sure"
    assert match_name("il latte intero", cat).kind == "sure"


def test_subset_is_probable(db):
    cat = _catalog("latte intero", "yogurt greco")
    assert match_name("latte", cat).kind == "probable"
    assert match_name("yogurt", cat).kind == "probable"


def test_new_product(db):
    cat = _catalog("mozzarella")
    assert match_name("biscotti", cat).kind == "new"
    assert match_name("anything", []).kind == "new"


def test_synonym_probable_then_alias(db):
    # Criterio 9: "latte parzialmente scremato" con "latte p.s." in catalogo
    cat = _catalog("latte p.s.")
    m = match_name("latte parzialmente scremato", cat)
    assert m.kind == "probable"
    with session_scope() as s:
        inventory.add_alias(s, m.product_id, "latte parzialmente scremato")
    with session_scope() as s:
        cat = load_catalog(s)
    assert match_name("latte parzialmente scremato", cat).kind == "sure"


def test_search_products(db):
    _catalog("latte intero", "mozzarella", "yogurt greco")
    with session_scope() as s:
        res = search_products(s, "latte")
        assert res and res[0][0].name == "latte intero"
        assert search_products(s, "xyz") == []
