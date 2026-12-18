-- Only the local PostgreSQL process owner can administer this cluster.
\getenv app_password POSTGRES_PASSWORD
CREATE ROLE guard LOGIN PASSWORD :'app_password' NOSUPERUSER NOCREATEDB NOCREATEROLE;
ALTER ROLE postgres PASSWORD NULL;
REVOKE ALL ON DATABASE guard FROM PUBLIC;
GRANT CONNECT ON DATABASE guard TO guard;
GRANT USAGE, CREATE ON SCHEMA public TO guard;
