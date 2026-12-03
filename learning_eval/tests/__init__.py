"""离线设施测试；python -m learning_eval test。"""


# Local integration tests use the synthetic schema on the shared MySQL instance.
import os
os.environ.setdefault("PET_MYSQL_DATABASE", "muelsyse")
