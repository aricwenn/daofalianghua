"""Pluggable Strategy Layer (`strategies/`)."""

from strategies.spear_v52 import SpearV52Strategy

REGISTERED_STRATEGIES = [
    {
        "id": "spear_v52",
        "name": "退學熔斷矛 v5.2（09:25 競價雙王）",
        "role": "進攻矛（情緒週期龍頭）",
        "status": "ACTIVE",
        "cls": SpearV52Strategy,
        "desc": "養家熔斷閘門 + 退學12%防線 + 空間獨龍 / 炸板強修復 Rank#1，4年實測年化 +144.1% / Calmar 3.79。",
    },
    {
        "id": "etf_shield_planned",
        "name": "場內 ETF 動量輪動盾（階段二預留）",
        "role": "防守盾（低相關資產配置）",
        "status": "PLANNED_STAGE2",
        "cls": None,
        "desc": "在 v5.2 熔斷空倉或退潮期接管閒置資金（寬基/紅利/跨境/黃金 ETF），平滑組合整體回撤。",
    },
]
