--
-- PostgreSQL database dump
--

-- Dumped from database version 16.9
-- Dumped by pg_dump version 16.9

SET statement_timeout = 0;
SET lock_timeout = 0;
SET idle_in_transaction_session_timeout = 0;
SET client_encoding = 'UTF8';
SET standard_conforming_strings = on;
SELECT pg_catalog.set_config('search_path', '', false);
SET check_function_bodies = false;
SET xmloption = content;
SET client_min_messages = warning;
SET row_security = off;

SET default_tablespace = '';

SET default_table_access_method = heap;

--
-- Name: alembic_version; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.alembic_version (
    version_num character varying(32) NOT NULL
);


--
-- Name: sai_org_runtime; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.sai_org_runtime (
    org_id uuid NOT NULL,
    running integer DEFAULT 0 NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_sai_org_runtime_running CHECK ((running >= 0))
);


--
-- Name: sai_subject_grant; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.sai_subject_grant (
    id uuid NOT NULL,
    org_id uuid NOT NULL,
    subject_type character varying(64) NOT NULL,
    subject_id uuid NOT NULL,
    user_id uuid NOT NULL,
    permission character varying(16) DEFAULT 'view'::character varying NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    deleted_at timestamp with time zone
);


--
-- Name: sai_task; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.sai_task (
    id uuid NOT NULL,
    org_id uuid NOT NULL,
    site_id uuid,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    created_by uuid,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    deleted_at timestamp with time zone,
    task_type character varying(64) NOT NULL,
    subject_type character varying(64) NOT NULL,
    subject_id uuid NOT NULL,
    input_payload jsonb NOT NULL,
    input_hash character varying(64) NOT NULL,
    status character varying(16) DEFAULT 'queued'::character varying NOT NULL,
    progress smallint DEFAULT '0'::smallint NOT NULL,
    error_code character varying(48),
    error_message text,
    output_version integer DEFAULT 0 NOT NULL,
    review_level character varying(16) DEFAULT 'none'::character varying NOT NULL,
    output_payload jsonb,
    attempts smallint DEFAULT '0'::smallint NOT NULL,
    max_attempts smallint DEFAULT '3'::smallint NOT NULL,
    enqueued_at timestamp with time zone DEFAULT now() NOT NULL,
    started_at timestamp with time zone,
    finished_at timestamp with time zone,
    CONSTRAINT ck_sai_task_attempts CHECK ((attempts >= 0)),
    CONSTRAINT ck_sai_task_progress CHECK (((progress >= 0) AND (progress <= 100))),
    CONSTRAINT ck_sai_task_review_level CHECK (((review_level)::text = ANY ((ARRAY['none'::character varying, 'auto'::character varying, 'human'::character varying])::text[]))),
    CONSTRAINT ck_sai_task_status CHECK (((status)::text = ANY ((ARRAY['queued'::character varying, 'running'::character varying, 'in_review'::character varying, 'succeeded'::character varying, 'failed'::character varying, 'cancelled'::character varying])::text[])))
);


--
-- Name: sai_task_event; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.sai_task_event (
    id uuid NOT NULL,
    org_id uuid NOT NULL,
    task_id uuid NOT NULL,
    at timestamp with time zone DEFAULT now() NOT NULL,
    from_status character varying(16),
    to_status character varying(16) NOT NULL,
    error_code character varying(48),
    note text
);


--
-- Name: alembic_version alembic_version_pkc; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.alembic_version
    ADD CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num);


--
-- Name: sai_org_runtime sai_org_runtime_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sai_org_runtime
    ADD CONSTRAINT sai_org_runtime_pkey PRIMARY KEY (org_id);


--
-- Name: sai_subject_grant sai_subject_grant_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sai_subject_grant
    ADD CONSTRAINT sai_subject_grant_pkey PRIMARY KEY (id);


--
-- Name: sai_task_event sai_task_event_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sai_task_event
    ADD CONSTRAINT sai_task_event_pkey PRIMARY KEY (id);


--
-- Name: sai_task sai_task_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sai_task
    ADD CONSTRAINT sai_task_pkey PRIMARY KEY (id);


--
-- Name: sai_subject_grant uq_sai_subject_grant; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sai_subject_grant
    ADD CONSTRAINT uq_sai_subject_grant UNIQUE (org_id, subject_type, subject_id, user_id, permission);


--
-- Name: ix_sai_subject_grant_user; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_sai_subject_grant_user ON public.sai_subject_grant USING btree (org_id, user_id);


--
-- Name: ix_sai_task_created_by; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_sai_task_created_by ON public.sai_task USING btree (created_by, created_at);


--
-- Name: ix_sai_task_event_task; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_sai_task_event_task ON public.sai_task_event USING btree (task_id, at);


--
-- Name: ix_sai_task_org_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_sai_task_org_status ON public.sai_task USING btree (org_id, status);


--
-- Name: ix_sai_task_subject; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_sai_task_subject ON public.sai_task USING btree (org_id, subject_type, subject_id);


--
-- Name: uq_sai_task_active_input; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_sai_task_active_input ON public.sai_task USING btree (org_id, input_hash) WHERE (((status)::text = ANY ((ARRAY['queued'::character varying, 'running'::character varying, 'in_review'::character varying])::text[])) AND (deleted_at IS NULL));


--
-- Name: sai_task_event sai_task_event_task_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sai_task_event
    ADD CONSTRAINT sai_task_event_task_id_fkey FOREIGN KEY (task_id) REFERENCES public.sai_task(id) ON DELETE CASCADE;


--
-- PostgreSQL database dump complete
--

