\getenv app_password DOCSYS_DB_PASSWORD
CREATE ROLE docsys LOGIN PASSWORD :'app_password';
GRANT CONNECT ON DATABASE docsys TO docsys;
