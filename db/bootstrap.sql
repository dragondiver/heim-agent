-- db/bootstrap.sql — einmalig als postgres-Superuser ausführen.
-- :'agent_pw' wird via psql -v agent_pw='...' übergeben.
CREATE DATABASE agent_tasks;
CREATE USER agent WITH PASSWORD :'agent_pw';
GRANT CONNECT ON DATABASE agent_tasks TO agent;
