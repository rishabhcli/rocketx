"""Market constants from the official physics doc (portal section 6, actions caps).

Values marked CONFIRM are read from the live server at kickoff and may change;
override them through DeskConfig rather than editing this file.
"""

# P2P uniform-price book
P2P_FEE = 0.005                 # 50 bps clearing fee
MAX_RESTING_ORDERS = 32         # per company
MAX_ORDER_QTY_T = 500.0         # per order
TTL_MIN, TTL_MAX, TTL_DEFAULT = 1, 1000, 240

# Earth spot
EARTH_ASK_MULT = 1.07           # 1 + spread/2, applied before impact and region
K_PROPELLANT = 0.00026          # lox, lh2, rp1, lch4
K_HEAVY = 0.0052                # xenon, metals, parts
SCRAP_MULT = 0.50               # non-export goods sold to Earth
PROPELLANTS = {"lox", "lh2", "rp1", "lch4"}

# NEV
INFRA_ACTIVE_MULT = 1.10
INFRA_WRECK_MULT = 0.05
WRECK_HEALTH = 0.05

# RFPs
RFP_BOND = 0.10                 # performance bond escrow, fraction of ask
RFP_MIN_FRACTION = 0.35         # bids must be 35%..100% of ceiling

# Credit and insurance
CREDIT_INTEREST_PER_TICK = 0.00015
CREDIT_ORIGINATION = 0.02
INSURANCE_PREMIUM = 0.08
INSURANCE_PAYOUT = 0.45

# Export demand curves: P = P_base / (1 + 0.65 * Q_world / Q_cap)
EXPORT_ELASTICITY = 0.65
EXPORT_CURVES = {
    "beamed_energy": {"p_base": 480.0, "q_cap_start": 115.0, "q_cap_end": 161.0},
    "orbital_compute": {"p_base": 620.0, "q_cap_start": 90.0, "q_cap_end": 128.0},
    "zero_g_manufacturing": {"p_base": 175_000.0, "q_cap_start": 62.0, "q_cap_end": 223.0},
    "rare_metals": {"p_base": 105_000.0, "q_cap_start": 135.0, "q_cap_end": 432.0},
}
# Commodity -> export curve and its own base price (zero-g and rare-metal indices)
EXPORT_COMMODITIES = {
    "zero_g_semiconductors": ("zero_g_manufacturing", 137_700.0),
    "zblan_fiber": ("zero_g_manufacturing", 175_000.0),
    "zero_g_biopharma": ("zero_g_manufacturing", 241_800.0),
    "refined_rare": ("rare_metals", 58_500.0),
    "thorium_isotopes": ("rare_metals", 92_000.0),
    "pgms": ("rare_metals", 105_000.0),
}

COMMODITIES = {
    "regolith", "water_ice", "lox", "lh2", "rp1", "lch4", "xenon", "metals",
    "silicon", "rare_earths", "refined_rare", "structural_parts", "avionics",
    "thorium_isotopes", "pgms", "zero_g_semiconductors", "zblan_fiber",
    "zero_g_biopharma",
}


def impact_k(commodity: str) -> float:
    return K_PROPELLANT if commodity in PROPELLANTS else K_HEAVY
