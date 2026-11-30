from tests.utils.common import load_state, send, logged_operation

SEED = None
DOMAIN_ID = None
ROLE = "tomador"  # "tomador" or "depositante".


@logged_operation("loan_broker", "delete_permissioned_domain")
def main():
    state_key = "tomador_domain_id" if ROLE == "tomador" else "depositante_domain_id"
    send({
        "TransactionType": "PermissionedDomainDelete",
        "DomainID": DOMAIN_ID or load_state()[state_key],
    }, "loan_broker", SEED)


if __name__ == "__main__":
    main()
