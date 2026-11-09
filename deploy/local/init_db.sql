-- Create extension in default database
CREATE EXTENSION IF NOT EXISTS vector;

-- Ensure expected application roles exist with full permissions
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = 'spotify') THEN
        CREATE ROLE spotify WITH LOGIN SUPERUSER PASSWORD 'spotify';
    ELSE
        ALTER ROLE spotify WITH PASSWORD 'spotify' SUPERUSER;
    END IF;

    IF NOT EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = 'spotify_ai') THEN
        CREATE ROLE spotify_ai WITH LOGIN SUPERUSER PASSWORD 'spotify';
    ELSE
        ALTER ROLE spotify_ai WITH PASSWORD 'spotify' SUPERUSER;
    END IF;

    IF NOT EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = 'devuser') THEN
        CREATE ROLE devuser WITH LOGIN SUPERUSER PASSWORD 'devpassword';
    ELSE
        ALTER ROLE devuser WITH PASSWORD 'devpassword' SUPERUSER;
    END IF;

    IF NOT EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = 'spotify_admin') THEN
        CREATE ROLE spotify_admin WITH LOGIN SUPERUSER PASSWORD 'test_password';
    ELSE
        ALTER ROLE spotify_admin WITH PASSWORD 'test_password' SUPERUSER;
    END IF;
END $$;

-- Ensure both database names exist
SELECT 'CREATE DATABASE spotify_ai OWNER spotify'
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'spotify_ai')\gexec

SELECT 'CREATE DATABASE litellm_db OWNER spotify'
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'litellm_db')\gexec

\c spotify_ai
CREATE EXTENSION IF NOT EXISTS vector;
GRANT ALL PRIVILEGES ON DATABASE spotify_ai TO spotify, spotify_ai, devuser, spotify_admin;

\c spotify
CREATE EXTENSION IF NOT EXISTS vector;
GRANT ALL PRIVILEGES ON DATABASE spotify TO spotify, spotify_ai, devuser, spotify_admin;
