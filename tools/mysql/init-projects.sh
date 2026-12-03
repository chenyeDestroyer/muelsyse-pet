#!/bin/bash
# Executed by the official MySQL entrypoint on a fresh data volume.
(
set -eu
for project in muelsyse sonora; do
    password=$(cat "/run/secrets/${project}_password")
    [[ "$password" =~ ^[a-f0-9]{64}$ ]] || exit 1
    MYSQL_PWD="$(cat /run/secrets/mysql_root)" mysql --protocol=socket -uroot <<SQL
CREATE DATABASE IF NOT EXISTS \`$project\` CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin;
CREATE USER IF NOT EXISTS '$project'@'%' IDENTIFIED BY '$password';
GRANT ALL PRIVILEGES ON \`$project\`.* TO '$project'@'%';
SQL
done
# The original muelsyse schema holds synthetic local evaluation fixtures.
MYSQL_PWD="$(cat /run/secrets/mysql_root)" mysql --protocol=socket -uroot <<'SQL'
CREATE DATABASE IF NOT EXISTS muelsyse_pet CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin;
GRANT ALL PRIVILEGES ON muelsyse_pet.* TO 'muelsyse'@'%';
SQL
)
