from tests.utils.common import address, send, logged_operation

GENESIS_SEED = None
DESTINATION = None
AMOUNT_DROPS = "10000000000"


@logged_operation("verificador", "fund_account")
def main():
    send({
        "TransactionType": "Payment",
        "Destination": DESTINATION or address("verificador"),
        "Amount": AMOUNT_DROPS,
    }, "genesis", GENESIS_SEED)


if __name__ == "__main__":
    main()
