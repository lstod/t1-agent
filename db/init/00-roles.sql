-- Runs once, on an empty data directory, as the postgres superuser.
--
-- One database, two schemas, two roles. The agent role has no grant of any kind on the
-- northwind schema: it reaches the provider's data only through the Go backend's API.

CREATE ROLE northwind LOGIN PASSWORD 'northwind';
CREATE ROLE agent LOGIN PASSWORD 'agent';

REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO northwind, agent;

CREATE SCHEMA northwind AUTHORIZATION northwind;
CREATE SCHEMA agent AUTHORIZATION agent;
REVOKE ALL ON SCHEMA northwind FROM PUBLIC;

CREATE EXTENSION IF NOT EXISTS vector SCHEMA public;

ALTER ROLE northwind SET search_path = northwind;
ALTER ROLE agent SET search_path = agent, public;
