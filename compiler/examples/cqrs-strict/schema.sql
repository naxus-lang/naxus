CREATE ROLE naxus_reader LOGIN;
CREATE ROLE naxus_writer LOGIN;
CREATE TABLE articles(
    id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    slug text UNIQUE NOT NULL DEFAULT md5(random()::text),
    title text NOT NULL DEFAULT '', description text NOT NULL DEFAULT '',
    body text NOT NULL DEFAULT '', "createdAt" timestamptz DEFAULT now(),
    "updatedAt" timestamptz DEFAULT now(), version integer NOT NULL DEFAULT 1
);
CREATE FUNCTION touch_article() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN NEW."updatedAt" := clock_timestamp(); RETURN NEW; END $$;
CREATE TRIGGER touch BEFORE UPDATE ON articles FOR EACH ROW EXECUTE FUNCTION touch_article();
GRANT USAGE ON SCHEMA public TO naxus_reader, naxus_writer;
GRANT SELECT ON articles TO naxus_reader;
GRANT SELECT, INSERT, UPDATE ON articles TO naxus_writer;
