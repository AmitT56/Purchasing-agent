from typing import Any

from extractor import PurchaseLogisticsAgent
from pricing_agent import StorePriceAgent
from validator_agent import PricingTruthValidatorAgent


def run_pipeline(user_text: str, money_type: str = "ILS") -> dict[str, Any]:
    extractor = PurchaseLogisticsAgent()
    pricing = StorePriceAgent()
    validator = PricingTruthValidatorAgent()

    extracted = extractor.extract(user_text)
    pricing_result = pricing.get_store_prices(extracted.get("items", []), target_currency=money_type)
    validation = validator.validate(extracted.get("items", []), pricing_result)

    return {
        "extracted": extracted,
        "pricing": pricing_result,
        "validation": validation,
    }

