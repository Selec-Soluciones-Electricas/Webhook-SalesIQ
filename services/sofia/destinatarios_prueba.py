import os


def cc_prueba_luis():
    correo = os.getenv(
        "SOFIA_PROD_TEST_MAIL_CC_LUIS", ""
    ).strip().lower()

    if correo != "gerencia@selec.cl":
        return {}

    return {
        "cc": [{
            "email": correo,
            "user_name": "Luis Hurtado",
        }]
    }
