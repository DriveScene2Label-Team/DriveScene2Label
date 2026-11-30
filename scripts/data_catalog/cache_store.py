"""The local catalog and AI service share a cache client, never their job queues."""
import sys
from common import REPO

sys.path.insert(0, str(REPO / 'ai-server'))
from services.result_cache import JsonCache

CACHE = JsonCache('catalog')
