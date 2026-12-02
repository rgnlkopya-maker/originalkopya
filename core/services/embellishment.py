"""Separate work histories for operations within Süsleme."""

BODICE_COVERING = "beden_kaplamasi"

EMBELLISHMENT_SUBSTAGES = {
    "pelerin_montesi": (
        "Pelerin Montesi", "Pelerin Yapma Sırasına Aldım", "Pelerin Montesine Başladım",
        "Pelerin Montesini Beklemeye Aldım", "Pelerin Montesine Tekrar Başladım",
        "Pelerin Montesini Bitirdim",
    ),
    "nakis_yapimi": (
        "Nakış Yapımı", "Nakış Yapma Sırasına Alındı", "Nakış Yapmaya Başladım",
        "Nakışı Beklemeye Aldım", "Nakışa Tekrar Başladım", "Nakışı Bitirdim",
    ),
    "pile_yapimi": (
        "Pile", "Pile Yapma Sırasına Alındı", "Pileye Başladım",
        "Pileyi Beklemeye Aldım", "Pileye Tekrar Başladım", "Pileyi Bitirdim",
    ),
    BODICE_COVERING: (
        "Beden Kaplaması", "Beden Kaplaması Sıraya Alındı", "Beden Kaplaması Başladı",
        "Beden Kaplaması Beklemeye Alındı", "Beden Kaplaması Tekrar Başladı",
        "Beden Kaplaması Bitti",
    ),
    "drape_yapimi": (
        "Drape", "Drape Sırasına Alındı", "Drapeye Başladım",
        "Drapeyi Beklemeye Aldım", "Drapeye Tekrar Başladım", "Drapeyi Bitirdim",
    ),
}
EMBELLISHMENT_STAGES = {"susleme_durum", "susleme_yardim", *EMBELLISHMENT_SUBSTAGES}
SUBSTAGE_VALUES = {"siraya_alindi", "basladi", "beklemede", "bitti"}
RESTART = "Tekrar Başladım"


def embellishment_label(stage, value, description=None):
    labels = EMBELLISHMENT_SUBSTAGES.get(stage)
    if not labels:
        return None
    index = {"siraya_alindi": 1, "basladi": 2, "beklemede": 3, "bitti": 5}.get(value)
    if value == "basladi" and (description or "").strip() == RESTART:
        index = 4
    return labels[index] if index is not None else None
