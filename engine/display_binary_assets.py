"""Fixed binary display resources, never directory enumeration or user grants."""
import os
from pathlib import Path

TILES = tuple(sorted({f'{suit}-{rank}' for suit in ('manzu', 'pinzu', 'souzu') for rank in range(1, 10)}
                     | {f'aka-{suit}-5' for suit in ('manzu', 'pinzu', 'souzu')}
                     | {'ton', 'nan', 'sha', 'pei', 'haku', 'hatsu', 'chun', 'facedown'}))
SOUNDS = tuple(sorted(('chombo-call', 'chombo-win', 'chombo-tenpai', 'chombo-noten',
                       'chombo-riichi', 'tile-discard', 'tile-collision', 'hand-topple', 'response-hint')))
ASSETS = tuple((name, 'image/png', 'skills/render-hand/assets/mahjong-tiles/' + name + '.png') for name in TILES) + (
    ('stick-100', 'image/png', 'assets/point-sticks/riichi-stick-100.png'),
    ('stick-1000', 'image/png', 'assets/point-sticks/riichi-stick-1000.png')) + tuple(
    ('sound-' + name, 'audio/wav', 'assets/sounds/' + name + '.wav') for name in SOUNDS)
NAMES = frozenset(row[2] for row in ASSETS)
MAX_BYTES = 1048576
MAX_TOTAL = 16777216


def _allowed(path):
    if path not in NAMES:
        raise ValueError('DISPLAY_ASSETS_UNAVAILABLE')


def display_assets(root):
    files = None
    try:
        if os.name == 'posix':
            from engine.knowledge_files import KnowledgeFiles
            files = KnowledgeFiles(root, _allowed)
        result = []
        total = 0
        for name, media, path in ASSETS:
            if files is not None:
                raw = files.read(path, MAX_BYTES)
            else:
                # Non-POSIX legacy access is outside this POSIX certification.
                target = Path(root) / path
                if target.is_symlink() or target.stat().st_size > MAX_BYTES:
                    raise ValueError()
                with target.open('rb') as stream:
                    raw = stream.read(MAX_BYTES + 1)
                if len(raw) > MAX_BYTES:
                    raise ValueError()
            total += len(raw)
            if total > MAX_TOTAL:
                raise ValueError()
            result.append((name, media, raw))
        return result
    except (OSError, ValueError, TypeError):
        raise ValueError('DISPLAY_ASSETS_UNAVAILABLE') from None
    finally:
        if files is not None:
            files.close()
