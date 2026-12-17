"""Single fixed product-guide locale asset; no request-selected paths."""
from engine.knowledge_files import KnowledgeFiles
from engine.runtime_config import parse_json

ASSET_PATH = 'locales/ja-JP/conversation.json'
MAX_BYTES = 131072


def product_resource(root):
    files = None
    try:
        def allowed(path):
            if path != ASSET_PATH:
                raise ValueError()
        files = KnowledgeFiles(root, allowed)
        resource = parse_json(files.read(ASSET_PATH, MAX_BYTES))
        if (type(resource) is not dict or resource.get('locale') != 'ja-JP'
                or type(resource.get('source_version')) is not str
                or type(resource.get('source_sha256')) is not str
                or type(resource.get('products')) is not dict
                or not resource['products']
                or any(type(key) is not str or type(value) is not str
                       for key, value in resource['products'].items())):
            raise ValueError()
        return resource
    except (OSError, ValueError, TypeError, RecursionError):
        raise ValueError('PRODUCT_LOCALIZATION_UNAVAILABLE') from None
    finally:
        if files is not None:
            files.close()
