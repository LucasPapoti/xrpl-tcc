"""In-memory field definitions for xrpl-py 5.0.0; installed files stay unchanged.

Os campos da extensão ``PistisLending`` (``BorrowerDomainID``, Hash256 nº 42, e
``CredentialIssuer``, AccountID nº 32) só existem no *fork*. N09: o registro só é permitido
nos perfis ``local`` e ``privada`` (``src/pistis/infrastructure/config/networks.py``); nas
redes públicas o codec fica o oficial do xrpl-py (``configure_codec`` desfaz o registro).
"""

from xrpl.core.binarycodec.definitions import definitions
from xrpl.core.binarycodec.definitions.field_header import FieldHeader
from xrpl.core.binarycodec.definitions.field_info import FieldInfo

PISTIS_FIELDS = (
    ("BorrowerDomainID", "DomainID", 42),
    ("CredentialIssuer", "Issuer", 32),
)


class PistisCodecNotAllowed(RuntimeError):
    """``register_pistis_fields`` fora dos perfis L e P."""


def _check_profile(profile):
    if profile is None:
        from src.pistis.infrastructure.config.networks import active_profile
        profile = active_profile()
    if not profile.pistis_codec:
        raise PistisCodecNotAllowed(
            f"campos Pistis não podem ser registrados no perfil {profile.name}: o "
            "PistisLending só existe no fork (perfis local e privada)")


def pistis_fields_registered():
    return all(name in definitions._FIELD_INFO_MAP for name, _, _ in PISTIS_FIELDS)


def register_pistis_fields(profile=None):
    _check_profile(profile)
    for name, template, ordinal in PISTIS_FIELDS:
        metadata = {**definitions._DEFINITIONS["FIELDS"][template], "nth": ordinal}
        definitions._DEFINITIONS["FIELDS"][name] = metadata
        definitions._FIELD_INFO_MAP[name] = FieldInfo(
            ordinal, metadata["isVLEncoded"], metadata["isSerialized"],
            metadata["isSigningField"], metadata["type"],
        )
        header = FieldHeader(definitions._TYPE_ORDINAL_MAP[metadata["type"]], ordinal)
        definitions._FIELD_HEADER_NAME_MAP[header] = name


def unregister_pistis_fields():
    """Desfaz ``register_pistis_fields`` (perfis públicos e testes de seleção de codec)."""
    for name, template, ordinal in PISTIS_FIELDS:
        metadata = definitions._DEFINITIONS["FIELDS"].get(name)
        definitions._DEFINITIONS["FIELDS"].pop(name, None)
        definitions._FIELD_INFO_MAP.pop(name, None)
        type_name = (metadata or definitions._DEFINITIONS["FIELDS"][template])["type"]
        header = FieldHeader(definitions._TYPE_ORDINAL_MAP[type_name], ordinal)
        if definitions._FIELD_HEADER_NAME_MAP.get(header) == name:
            del definitions._FIELD_HEADER_NAME_MAP[header]
