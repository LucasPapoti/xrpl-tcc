"""In-memory field definitions for xrpl-py 5.0.0; installed files stay unchanged."""

from xrpl.core.binarycodec.definitions import definitions
from xrpl.core.binarycodec.definitions.field_header import FieldHeader
from xrpl.core.binarycodec.definitions.field_info import FieldInfo


def register_pistis_fields():
    for name, template, ordinal in (
        ("BorrowerDomainID", "DomainID", 42),
        ("CredentialIssuer", "Issuer", 32),
    ):
        metadata = {**definitions._DEFINITIONS["FIELDS"][template], "nth": ordinal}
        definitions._DEFINITIONS["FIELDS"][name] = metadata
        definitions._FIELD_INFO_MAP[name] = FieldInfo(
            ordinal, metadata["isVLEncoded"], metadata["isSerialized"],
            metadata["isSigningField"], metadata["type"],
        )
        header = FieldHeader(definitions._TYPE_ORDINAL_MAP[metadata["type"]], ordinal)
        definitions._FIELD_HEADER_NAME_MAP[header] = name
