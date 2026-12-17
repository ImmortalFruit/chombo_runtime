"""Bounded profile metadata reads and the explicit in-memory scope document."""
from engine.direct_profile_file import read_profile_json,MAX_BYTES
from engine.rule_catalog_assets import CatalogDocument,SCOPE
from engine.runtime_config import parse_json


def read_metadata_document(source):
    if type(source) is CatalogDocument:
        try:
            if type(source.name) is not str or source.name!=SCOPE or type(source.raw) is not bytes or len(source.raw)>MAX_BYTES:raise ValueError()
            document=parse_json(source.raw)
            if type(document) is not dict:raise ValueError()
            return document
        except (ValueError,TypeError,RecursionError):raise ValueError('PROFILE_METADATA_UNAVAILABLE') from None
    return read_profile_json(source)
