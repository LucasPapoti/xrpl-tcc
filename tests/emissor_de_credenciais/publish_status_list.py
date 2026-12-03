from tests.utils.did import run


def main():
    # Publishes the Issuer's Bitstring Status List on IPFS; with the DID already on the ledger, republishes it (DIDSet).
    run("emissor_de_credenciais", "publish_status_list", {})


if __name__ == "__main__":
    main()
