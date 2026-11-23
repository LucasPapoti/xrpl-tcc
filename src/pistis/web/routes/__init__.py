from . import borrower, credential_issuer, depositor, documentation, flow, home, loan_broker

PAGES = {
    "": home.PAGE,
    "flow": flow.PAGE,
    "documentation": documentation.PAGE,
    "loan-broker": loan_broker.PAGE,
    "depositor": depositor.PAGE,
    "borrower": borrower.PAGE,
    "credential-issuer": credential_issuer.PAGE,
}
