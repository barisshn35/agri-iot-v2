import os

INFRA_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_INVENTORY = os.path.join(INFRA_DIR, "inventory.yml")
