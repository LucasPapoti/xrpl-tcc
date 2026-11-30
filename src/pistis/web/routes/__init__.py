from . import tomador, emissor_de_credenciais, depositante, documentation, flow, home, loan_broker

PAGES = {
    "": home.PAGE,
    "flow": flow.PAGE,
    "documentation": documentation.PAGE,
    "loan-broker": loan_broker.PAGE,
    "depositante": depositante.PAGE,
    "tomador": tomador.PAGE,
    "emissor-de-credenciais": emissor_de_credenciais.PAGE,
}
