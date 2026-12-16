"""결제 연동이 준비될 때까지 무료 미리보기만 제공한다."""

import os


def status():
    required = os.environ.get("REPORT_PAYMENT_REQUIRED", "0") != "0"
    return {
        "paymentRequired": required,
        "accessConfigured": False,
        "checkoutUrl": "",
        "localPreview": not required,
    }


def authorize():
    current = status()
    if not current["paymentRequired"]:
        return True, current
    return False, {
        "error": "유료 리포트 결제를 아직 이용할 수 없어요.",
        "code": "payment_required",
        "checkoutUrl": "",
    }
