"""Modèle EN 16931 minimal : facture, parties, lignes, ventilation TVA et totaux.

Les montants sont des ``Decimal`` ; les arrondis se font à 2 décimales, au plus proche
(demi vers le haut). Les totaux sont toujours calculés depuis les lignes, les remises et les
frais : la comparaison avec les totaux déclarés par la source relève des contrôles BR-CO-*.
"""

from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

ZERO = Decimal("0.00")


def round_amount(value: Decimal) -> Decimal:
    """Arrondit un montant à 2 décimales (BR-DEC-*)."""
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class Address:
    """Adresse postale du vendeur (BG-5) ou de l'acheteur (BG-8)."""

    country: str  # BT-40 / BT-55
    line: str | None = None  # BT-35 / BT-50
    city: str | None = None  # BT-37 / BT-52
    postcode: str | None = None  # BT-38 / BT-53


@dataclass(frozen=True)
class Party:
    """Vendeur (BG-4) ou acheteur (BG-7)."""

    name: str  # BT-27 / BT-44
    address: Address  # BG-5 / BG-8
    vat_id: str | None = None  # BT-31 / BT-48
    legal_id: str | None = None  # BT-30 / BT-47
    global_id: str | None = None  # BT-29 / BT-46 (GLN en EANCOM)


@dataclass(frozen=True)
class Line:
    """Ligne de facture (BG-25)."""

    identifier: str  # BT-126
    name: str  # BT-153
    quantity: Decimal  # BT-129
    unit_price: Decimal  # BT-146
    vat_category: str  # BT-151
    vat_rate: Decimal | None = None  # BT-152, absent pour la catégorie O
    unit: str = "C62"  # BT-130 (UN/ECE Rec. 20)
    base_quantity: Decimal = Decimal(1)  # BT-149
    seller_item_id: str | None = None  # BT-155
    standard_item_id: str | None = None  # BT-157 (GTIN)
    declared_net_amount: Decimal | None = None  # BT-131 tel que lu dans la source

    def __post_init__(self) -> None:
        if self.base_quantity <= 0:
            raise ValueError(f"ligne {self.identifier} : BT-149 doit être positive")

    @property
    def net_amount(self) -> Decimal:
        """BT-131 : valeur de la source si présente, sinon quantité x prix / base."""
        if self.declared_net_amount is not None:
            return round_amount(self.declared_net_amount)
        return round_amount(self.quantity * self.unit_price / self.base_quantity)


@dataclass(frozen=True)
class AllowanceCharge:
    """Remise (BG-20) ou frais (BG-21) au niveau du document."""

    amount: Decimal  # BT-92 / BT-99
    vat_category: str  # BT-95 / BT-102
    vat_rate: Decimal | None = None  # BT-96 / BT-103
    reason: str | None = None  # BT-97 / BT-104
    is_charge: bool = False


@dataclass(frozen=True)
class VatBreakdown:
    """Ventilation de TVA (BG-23) pour un couple catégorie / taux."""

    category: str  # BT-118
    rate: Decimal | None  # BT-119
    taxable_amount: Decimal  # BT-116
    tax_amount: Decimal  # BT-117
    exemption_reason: str | None = None  # BT-120


@dataclass
class Invoice:
    """Facture EN 16931 ; les totaux (BG-22) sont des propriétés calculées."""

    number: str  # BT-1
    issue_date: date  # BT-2
    seller: Party  # BG-4
    buyer: Party  # BG-7
    lines: list[Line] = field(default_factory=list)  # BG-25
    allowances_charges: list[AllowanceCharge] = field(default_factory=list)  # BG-20 / BG-21
    type_code: str = "380"  # BT-3
    currency: str = "EUR"  # BT-5
    due_date: date | None = None  # BT-9
    payment_terms: str | None = None  # BT-20
    buyer_reference: str | None = None  # BT-10
    order_reference: str | None = None  # BT-13
    paid_amount: Decimal = ZERO  # BT-113
    exemption_reasons: dict[str, str] = field(default_factory=dict)  # BT-120 par catégorie

    @property
    def vat_breakdown(self) -> list[VatBreakdown]:
        """BG-23, dans l'ordre d'apparition (BR-CO-17 : BT-117 = BT-116 x BT-119 / 100)."""
        bases: dict[tuple[str, Decimal | None], Decimal] = {}
        for line in self.lines:
            key = (line.vat_category, line.vat_rate)
            bases[key] = bases.get(key, ZERO) + line.net_amount
        for item in self.allowances_charges:
            key = (item.vat_category, item.vat_rate)
            amount = round_amount(item.amount)
            bases[key] = bases.get(key, ZERO) + (amount if item.is_charge else -amount)
        return [
            VatBreakdown(
                category=category,
                rate=rate,
                taxable_amount=base,
                tax_amount=round_amount(base * (rate or ZERO) / 100),
                exemption_reason=self.exemption_reasons.get(category),
            )
            for (category, rate), base in bases.items()
        ]

    @property
    def line_total(self) -> Decimal:
        """BT-106 : somme des BT-131 (BR-CO-10)."""
        return sum((line.net_amount for line in self.lines), ZERO)

    @property
    def allowance_total(self) -> Decimal:
        """BT-107 : somme des remises document (BR-CO-11)."""
        return sum(
            (round_amount(i.amount) for i in self.allowances_charges if not i.is_charge), ZERO
        )

    @property
    def charge_total(self) -> Decimal:
        """BT-108 : somme des frais document (BR-CO-12)."""
        return sum((round_amount(i.amount) for i in self.allowances_charges if i.is_charge), ZERO)

    @property
    def tax_exclusive_amount(self) -> Decimal:
        """BT-109 = BT-106 - BT-107 + BT-108 (BR-CO-13)."""
        return self.line_total - self.allowance_total + self.charge_total

    @property
    def tax_amount(self) -> Decimal:
        """BT-110 : somme des BT-117 (BR-CO-14)."""
        return sum((v.tax_amount for v in self.vat_breakdown), ZERO)

    @property
    def tax_inclusive_amount(self) -> Decimal:
        """BT-112 = BT-109 + BT-110 (BR-CO-15)."""
        return self.tax_exclusive_amount + self.tax_amount

    @property
    def amount_due(self) -> Decimal:
        """BT-115 = BT-112 - BT-113 (BR-CO-16, sans arrondi BT-114)."""
        return self.tax_inclusive_amount - round_amount(self.paid_amount)
