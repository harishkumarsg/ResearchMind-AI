-- ---------------------------------------------------------------------
-- 0008: papers.display_title — the title read from the PDF itself, shown
-- in place of the uploaded file name.
--
-- NOT YET APPLIED. Run this as the `postgres` role (Supabase SQL editor
-- or a postgres connection) BEFORE deploying the code that reads it.
-- NOT executed by the application.
--
-- Additive and non-destructive: one nullable column and one check
-- constraint. No existing column, index, policy, grant or row is altered
-- or dropped. Touches Postgres only — Qdrant, Supabase Storage and the
-- indexed vector data are entirely unaffected.
--
-- Preconditions inherited from earlier migrations, not re-declared here:
--   * papers exists (0001), with RLS forced and its owner-only policy.
--   * researchmind_app holds select, insert, update, delete on papers
--     (0007). Table-level privileges cover a new column, so no grant is
--     needed here.
-- ---------------------------------------------------------------------

-- ---------------------------------------------------------------------
-- WHY A NEW COLUMN, AND NOT A NEW VALUE IN `title`
--
-- papers.title holds the uploaded file name and stays that way. It is the
-- label stored with every passage in Qdrant, what named-paper questions
-- match against ("in the 2503.14162 paper ..."), and what duplicate
-- handling reports back. Rewriting it would change all three.
--
-- display_title is only ever shown. Its three states:
--   NULL  no title has been looked for yet (papers uploaded before 0008);
--   ''    one was looked for and none was found: show the file name, and
--         do not look again;
--   text  the title found on the paper's first page or in its metadata.
--
-- The length cap matches MAX_TITLE_CHARS in
-- app/services/title_extractor.py, which never returns anything longer.
-- ---------------------------------------------------------------------

alter table papers
  add column if not exists display_title text;

alter table papers
  drop constraint if exists papers_display_title_length;

alter table papers
  add constraint papers_display_title_length
  check (display_title is null or char_length(display_title) <= 300);
