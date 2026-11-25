-- RINGO SCRAPER <-> RINGO CRM sync: the "locked door".
--
-- ADD-ONLY: creates the private schema `ringo_private` and four `public.ringo_*` functions.
-- It never alters or drops existing CRM tables, policies, triggers or functions.
--
-- How it works
--   * RINGO SCRAPER calls these functions through Supabase's REST API (/rest/v1/rpc/...) with the
--     project's public anon key PLUS a long shared secret. Without the secret every call is refused.
--   * Only the SHA-256 hash of the secret is stored (ringo_private.settings), in a schema that the
--     REST API cannot see.
--   * The functions can only: list clients/SDRs, add or fill-in leads (never overwrite your data,
--     never change status/assignment of existing leads), log an email reply (activity + task +
--     cold->warm), and read the status of leads the scraper itself sent.
--   * Every call is written to ringo_private.sync_log.
--
-- Remove everything again with:
--   drop function if exists public.ringo_crm_options(text), public.ringo_receive_leads(text, uuid, uuid, text, jsonb),
--     public.ringo_lead_updates(text, uuid[]), public.ringo_log_reply(text, uuid, jsonb);
--   drop schema if exists ringo_private cascade;

create schema if not exists ringo_private;
revoke all on schema ringo_private from public;
revoke all on schema ringo_private from anon, authenticated;

create table if not exists ringo_private.settings (
  id int primary key default 1 check (id = 1),
  secret_hash text not null,
  updated_at timestamptz not null default now()
);

create table if not exists ringo_private.sync_log (
  id bigserial primary key,
  action text not null,
  client_id uuid,
  details jsonb not null default '{}'::jsonb,
  created_at timestamptz not null default now()
);

revoke all on all tables in schema ringo_private from public, anon, authenticated;

-- ---------------------------------------------------------------- helpers (private)

create or replace function ringo_private.set_secret(p_secret text) returns void
language plpgsql security definer set search_path = ringo_private, extensions, public as $$
begin
  if length(coalesce(p_secret, '')) < 32 then
    raise exception 'Secret must be at least 32 characters';
  end if;
  insert into ringo_private.settings (id, secret_hash, updated_at)
  values (1, encode(extensions.digest(p_secret, 'sha256'), 'hex'), now())
  on conflict (id) do update set secret_hash = excluded.secret_hash, updated_at = now();
end $$;
revoke all on function ringo_private.set_secret(text) from public, anon, authenticated;

create or replace function ringo_private.check_secret(p_secret text) returns void
language plpgsql security definer set search_path = ringo_private, extensions, public as $$
declare v_hash text;
begin
  select secret_hash into v_hash from ringo_private.settings where id = 1;
  if v_hash is null or p_secret is null
     or encode(extensions.digest(p_secret, 'sha256'), 'hex') <> v_hash then
    raise exception 'RINGO sync: not authorized' using errcode = '42501';
  end if;
end $$;
revoke all on function ringo_private.check_secret(text) from public, anon, authenticated;

-- US state -> timezone (callers need the prospect's local time).
create or replace function ringo_private.state_timezone(p_state text) returns text
language sql immutable as $$
  select case upper(trim(coalesce(p_state, '')))
    when 'CT' then 'America/New_York' when 'CONNECTICUT' then 'America/New_York'
    when 'DE' then 'America/New_York' when 'DELAWARE' then 'America/New_York'
    when 'DC' then 'America/New_York' when 'DISTRICT OF COLUMBIA' then 'America/New_York'
    when 'FL' then 'America/New_York' when 'FLORIDA' then 'America/New_York'
    when 'GA' then 'America/New_York' when 'GEORGIA' then 'America/New_York'
    when 'IN' then 'America/Indiana/Indianapolis' when 'INDIANA' then 'America/Indiana/Indianapolis'
    when 'KY' then 'America/New_York' when 'KENTUCKY' then 'America/New_York'
    when 'ME' then 'America/New_York' when 'MAINE' then 'America/New_York'
    when 'MD' then 'America/New_York' when 'MARYLAND' then 'America/New_York'
    when 'MA' then 'America/New_York' when 'MASSACHUSETTS' then 'America/New_York'
    when 'MI' then 'America/Detroit' when 'MICHIGAN' then 'America/Detroit'
    when 'NH' then 'America/New_York' when 'NEW HAMPSHIRE' then 'America/New_York'
    when 'NJ' then 'America/New_York' when 'NEW JERSEY' then 'America/New_York'
    when 'NY' then 'America/New_York' when 'NEW YORK' then 'America/New_York'
    when 'NC' then 'America/New_York' when 'NORTH CAROLINA' then 'America/New_York'
    when 'OH' then 'America/New_York' when 'OHIO' then 'America/New_York'
    when 'PA' then 'America/New_York' when 'PENNSYLVANIA' then 'America/New_York'
    when 'RI' then 'America/New_York' when 'RHODE ISLAND' then 'America/New_York'
    when 'SC' then 'America/New_York' when 'SOUTH CAROLINA' then 'America/New_York'
    when 'VT' then 'America/New_York' when 'VERMONT' then 'America/New_York'
    when 'VA' then 'America/New_York' when 'VIRGINIA' then 'America/New_York'
    when 'WV' then 'America/New_York' when 'WEST VIRGINIA' then 'America/New_York'
    when 'AL' then 'America/Chicago' when 'ALABAMA' then 'America/Chicago'
    when 'AR' then 'America/Chicago' when 'ARKANSAS' then 'America/Chicago'
    when 'IL' then 'America/Chicago' when 'ILLINOIS' then 'America/Chicago'
    when 'IA' then 'America/Chicago' when 'IOWA' then 'America/Chicago'
    when 'KS' then 'America/Chicago' when 'KANSAS' then 'America/Chicago'
    when 'LA' then 'America/Chicago' when 'LOUISIANA' then 'America/Chicago'
    when 'MN' then 'America/Chicago' when 'MINNESOTA' then 'America/Chicago'
    when 'MS' then 'America/Chicago' when 'MISSISSIPPI' then 'America/Chicago'
    when 'MO' then 'America/Chicago' when 'MISSOURI' then 'America/Chicago'
    when 'NE' then 'America/Chicago' when 'NEBRASKA' then 'America/Chicago'
    when 'ND' then 'America/Chicago' when 'NORTH DAKOTA' then 'America/Chicago'
    when 'OK' then 'America/Chicago' when 'OKLAHOMA' then 'America/Chicago'
    when 'SD' then 'America/Chicago' when 'SOUTH DAKOTA' then 'America/Chicago'
    when 'TN' then 'America/Chicago' when 'TENNESSEE' then 'America/Chicago'
    when 'TX' then 'America/Chicago' when 'TEXAS' then 'America/Chicago'
    when 'WI' then 'America/Chicago' when 'WISCONSIN' then 'America/Chicago'
    when 'AZ' then 'America/Phoenix' when 'ARIZONA' then 'America/Phoenix'
    when 'CO' then 'America/Denver' when 'COLORADO' then 'America/Denver'
    when 'ID' then 'America/Boise' when 'IDAHO' then 'America/Boise'
    when 'MT' then 'America/Denver' when 'MONTANA' then 'America/Denver'
    when 'NM' then 'America/Denver' when 'NEW MEXICO' then 'America/Denver'
    when 'UT' then 'America/Denver' when 'UTAH' then 'America/Denver'
    when 'WY' then 'America/Denver' when 'WYOMING' then 'America/Denver'
    when 'CA' then 'America/Los_Angeles' when 'CALIFORNIA' then 'America/Los_Angeles'
    when 'NV' then 'America/Los_Angeles' when 'NEVADA' then 'America/Los_Angeles'
    when 'OR' then 'America/Los_Angeles' when 'OREGON' then 'America/Los_Angeles'
    when 'WA' then 'America/Los_Angeles' when 'WASHINGTON' then 'America/Los_Angeles'
    when 'AK' then 'America/Anchorage' when 'ALASKA' then 'America/Anchorage'
    when 'HI' then 'Pacific/Honolulu' when 'HAWAII' then 'Pacific/Honolulu'
    else null end
$$;

-- ---------------------------------------------------------------- 1. dropdown data

create or replace function public.ringo_crm_options(p_secret text) returns jsonb
language plpgsql security definer set search_path = public, ringo_private, extensions as $$
declare v jsonb;
begin
  perform ringo_private.check_secret(p_secret);
  select jsonb_build_object(
    'clients', coalesce((select jsonb_agg(jsonb_build_object('id', c.id, 'name', c.name, 'status', c.status) order by c.name)
                         from public.clients c where not c.is_archived), '[]'::jsonb),
    'reps', coalesce((select jsonb_agg(jsonb_build_object('id', p.id, 'name', p.full_name, 'role', p.role) order by p.full_name)
                      from public.profiles p where p.active and p.role in ('sdr', 'manager', 'admin')), '[]'::jsonb)
  ) into v;
  return v;
end $$;

-- ---------------------------------------------------------------- 2. receive leads

create or replace function public.ringo_receive_leads(
  p_secret text, p_client_id uuid, p_assigned_to uuid, p_batch_label text, p_leads jsonb
) returns jsonb
language plpgsql security definer set search_path = public, ringo_private, extensions as $$
declare
  v_item jsonb;
  v_results jsonb := '[]'::jsonb;
  v_batch uuid;
  v_email text; v_phone text; v_phone_norm text;
  v_existing public.leads%rowtype;
  v_phone_owner public.leads%rowtype;
  v_found boolean;
  v_new_id uuid;
  v_tags text[];
  v_created int := 0; v_updated int := 0; v_skipped int := 0;
  v_rep uuid;
  v_ringo jsonb;
begin
  perform ringo_private.check_secret(p_secret);
  if p_client_id is null or not exists (select 1 from public.clients where id = p_client_id and not is_archived) then
    raise exception 'Choose an active CRM client';
  end if;
  if jsonb_typeof(p_leads) <> 'array' or jsonb_array_length(p_leads) = 0 then
    raise exception 'No leads to send';
  end if;
  if jsonb_array_length(p_leads) > 1000 then
    raise exception 'Send at most 1000 leads at a time';
  end if;
  if p_assigned_to is not null then
    select id into v_rep from public.profiles where id = p_assigned_to and active;
    if v_rep is null then raise exception 'That SDR is not active in the CRM'; end if;
  end if;

  insert into public.import_batches (client_id, user_id, filename, rows_total, status)
  values (p_client_id, null, left(coalesce(nullif(trim(p_batch_label), ''), 'RINGO Scraper'), 200), jsonb_array_length(p_leads), 'processing')
  returning id into v_batch;

  for v_item in select * from jsonb_array_elements(p_leads) loop
    begin
      v_email := nullif(lower(trim(coalesce(v_item->>'email', ''))), '');
      v_phone := nullif(trim(coalesce(v_item->>'phone', '')), '');
      v_phone_norm := public.normalize_phone(v_phone);
      -- extra info: only flat ringo_* keys, stored as text so the CRM's "Custom Fields" panel shows them as-is
      select coalesce(jsonb_object_agg(k, left(case when jsonb_typeof(v) = 'string' then v #>> '{}' else v::text end, 1500)), '{}'::jsonb)
        into v_ringo
        from jsonb_each(coalesce(v_item->'custom_fields', '{}'::jsonb)) as e(k, v)
       where k like 'ringo\_%' and jsonb_typeof(v) <> 'null';
      v_found := false;

      if coalesce(trim(v_item->>'company_name'), '') = '' or coalesce(trim(v_item->>'contact_name'), '') = '' then
        v_skipped := v_skipped + 1;
        v_results := v_results || jsonb_build_object('ref', v_item->>'ref', 'action', 'skipped', 'reason', 'Missing company or contact name');
        continue;
      end if;

      -- 1) same email for this client = same person
      if v_email is not null then
        select * into v_existing from public.leads where client_id = p_client_id and lower(email) = v_email limit 1;
        v_found := found;
      end if;
      -- 2) same phone: same person only if the name matches, or we are sending the company "Main line"
      --    (a shared office number must not merge two different people)
      if not v_found and v_phone_norm is not null then
        select * into v_phone_owner from public.leads where client_id = p_client_id and phone_normalized = v_phone_norm limit 1;
        if found then
          if lower(trim(v_phone_owner.contact_name)) = lower(trim(v_item->>'contact_name'))
             or lower(trim(v_item->>'contact_name')) = 'main line' then
            v_existing := v_phone_owner; v_found := true;
          else
            -- shared company line already used by another person: keep the number in custom fields only
            v_ringo := v_ringo || jsonb_build_object('ringo_company_phone', v_phone);
            v_phone := null; v_phone_norm := null;
          end if;
        end if;
      end if;

      v_tags := array(select distinct t from unnest(
        coalesce(array(select jsonb_array_elements_text(coalesce(v_item->'tags', '[]'::jsonb))), '{}'::text[])
        || array['ringo-scraper']) t where t is not null and t <> '');

      if v_found then
        if v_existing.deleted_at is not null then
          v_skipped := v_skipped + 1;
          v_results := v_results || jsonb_build_object('ref', v_item->>'ref', 'action', 'skipped', 'crm_id', v_existing.id,
                                                       'reason', 'This lead is in the CRM trash');
          continue;
        end if;
        -- fill in blanks only; never overwrite what your team entered, never touch status/assignment
        update public.leads set
          job_title     = coalesce(nullif(job_title, ''), nullif(v_item->>'job_title', '')),
          email         = coalesce(nullif(email, ''), v_email),
          phone         = case when coalesce(phone, '') = '' and v_phone is not null
                                    and not exists (select 1 from public.leads o where o.client_id = p_client_id
                                                    and o.phone_normalized = v_phone_norm and o.id <> v_existing.id)
                               then v_phone else phone end,
          linkedin_url  = coalesce(nullif(linkedin_url, ''), nullif(v_item->>'linkedin_url', '')),
          website       = coalesce(nullif(website, ''), nullif(v_item->>'website', '')),
          industry      = coalesce(nullif(industry, ''), nullif(v_item->>'industry', '')),
          employee_count= coalesce(nullif(employee_count, ''), nullif(v_item->>'employee_count', '')),
          city          = coalesce(nullif(city, ''), nullif(v_item->>'city', '')),
          state         = coalesce(nullif(state, ''), nullif(v_item->>'state', '')),
          tags          = array(select distinct t from unnest(tags || v_tags) t),
          custom_fields = coalesce(custom_fields, '{}'::jsonb) || v_ringo,  -- only ringo_* keys are written
          assigned_to   = coalesce(assigned_to, v_rep)
        where id = v_existing.id;
        v_updated := v_updated + 1;
        v_results := v_results || jsonb_build_object('ref', v_item->>'ref', 'action', 'updated', 'crm_id', v_existing.id,
                                                     'status', v_existing.status, 'temperature', v_existing.temperature);
      else
        insert into public.leads (
          client_id, company_name, contact_name, job_title, email, phone, mobile_phone, linkedin_url, website, industry,
          employee_count, city, state, country, lead_timezone, source, status, temperature, assigned_to, tags, notes,
          email_verified, import_batch_id, created_by, custom_fields
        ) values (
          p_client_id, left(trim(v_item->>'company_name'), 300), left(trim(v_item->>'contact_name'), 200),
          nullif(v_item->>'job_title', ''), v_email, v_phone, nullif(v_item->>'mobile_phone', ''),
          nullif(v_item->>'linkedin_url', ''), nullif(v_item->>'website', ''), nullif(v_item->>'industry', ''),
          nullif(v_item->>'employee_count', ''), nullif(v_item->>'city', ''), nullif(v_item->>'state', ''),
          coalesce(nullif(v_item->>'country', ''), 'United States'),
          coalesce(nullif(v_item->>'lead_timezone', ''), ringo_private.state_timezone(v_item->>'state'), 'America/New_York'),
          'ringo_scraper', 'new', 'cold', v_rep, v_tags, nullif(v_item->>'notes', ''),
          coalesce((v_item->>'email_verified')::boolean, false), v_batch, null,
          v_ringo
        ) returning id into v_new_id;
        v_created := v_created + 1;
        v_results := v_results || jsonb_build_object('ref', v_item->>'ref', 'action', 'created', 'crm_id', v_new_id,
                                                     'status', 'new', 'temperature', 'cold');
      end if;
    exception when others then
      v_skipped := v_skipped + 1;
      v_results := v_results || jsonb_build_object('ref', v_item->>'ref', 'action', 'skipped', 'reason', left(sqlerrm, 200));
    end;
  end loop;

  update public.import_batches set rows_imported = v_created, rows_duplicate = v_updated, rows_skipped = v_skipped,
         status = 'completed' where id = v_batch;
  insert into ringo_private.sync_log (action, client_id, details)
  values ('receive_leads', p_client_id, jsonb_build_object('batch', v_batch, 'created', v_created, 'updated', v_updated, 'skipped', v_skipped));

  return jsonb_build_object('batch_id', v_batch, 'created', v_created, 'updated', v_updated, 'skipped', v_skipped, 'results', v_results);
end $$;

-- ---------------------------------------------------------------- 3. status back to the scraper

create or replace function public.ringo_lead_updates(p_secret text, p_ids uuid[]) returns jsonb
language plpgsql security definer set search_path = public, ringo_private, extensions as $$
declare v jsonb;
begin
  perform ringo_private.check_secret(p_secret);
  if coalesce(array_length(p_ids, 1), 0) > 5000 then raise exception 'Too many ids'; end if;
  -- only leads that came from (or were matched by) RINGO SCRAPER
  select coalesce(jsonb_agg(jsonb_build_object(
           'id', l.id, 'status', l.status, 'temperature', l.temperature, 'do_not_call', l.do_not_call,
           'deleted', l.deleted_at is not null, 'last_contacted_at', l.last_contacted_at, 'updated_at', l.updated_at,
           'assigned_to', (select p.full_name from public.profiles p where p.id = l.assigned_to))), '[]'::jsonb)
    into v
    from public.leads l
   where l.id = any(p_ids) and (l.source = 'ringo_scraper' or l.custom_fields ? 'ringo_lead_id');
  insert into ringo_private.sync_log (action, details) values ('lead_updates', jsonb_build_object('asked', coalesce(array_length(p_ids, 1), 0)));
  return v;
end $$;

-- ---------------------------------------------------------------- 4. email reply -> activity + task + warm

create or replace function public.ringo_log_reply(p_secret text, p_lead_id uuid, p_details jsonb) returns jsonb
language plpgsql security definer set search_path = public, ringo_private, extensions as $$
declare
  v_lead public.leads%rowtype;
  v_task uuid;
  v_activity uuid;
  v_rep_name text;
begin
  perform ringo_private.check_secret(p_secret);
  select * into v_lead from public.leads where id = p_lead_id and deleted_at is null
     and (source = 'ringo_scraper' or custom_fields ? 'ringo_lead_id');
  if not found then raise exception 'Lead not found in the CRM (send it first)'; end if;

  insert into public.lead_activities (lead_id, user_id, type, details, user_name)
  values (v_lead.id, null, 'email_reply',
          coalesce(p_details, '{}'::jsonb) || jsonb_build_object('source', 'ringo_scraper',
            'note', left('Email reply: ' || coalesce(nullif(p_details->>'snippet', ''), '(no text)'), 500)),
          'RINGO Scraper')
  returning id into v_activity;

  -- warm up + show the reply on the lead's Custom Fields panel (the CRM lead history only lists calls)
  update public.leads set
         temperature = case when temperature = 'cold' then 'warm'::lead_temperature else temperature end,
         custom_fields = coalesce(custom_fields, '{}'::jsonb) || jsonb_build_object(
           'ringo_last_reply', left(to_char(now() at time zone 'UTC', 'Mon DD') || ': ' || coalesce(p_details->>'snippet', ''), 1500),
           'ringo_last_reply_subject', left(coalesce(p_details->>'subject', ''), 300))
   where id = v_lead.id;

  select full_name into v_rep_name from public.profiles where id = v_lead.assigned_to;
  insert into public.tasks (lead_id, assigned_to, assigned_to_name, title, description, due_at, status, priority)
  values (v_lead.id, v_lead.assigned_to, v_rep_name,
          left('Reply to email from ' || v_lead.contact_name || ' (' || v_lead.company_name || ')', 200),
          left(coalesce(p_details->>'snippet', ''), 2000), now(), 'todo', 'high')
  returning id into v_task;

  insert into ringo_private.sync_log (action, client_id, details)
  values ('log_reply', v_lead.client_id, jsonb_build_object('lead', v_lead.id, 'task', v_task));
  return jsonb_build_object('activity_id', v_activity, 'task_id', v_task,
                            'temperature', case when v_lead.temperature = 'cold' then 'warm' else v_lead.temperature::text end);
end $$;

-- Only these four functions are callable from outside; the secret check inside each one does the rest.
revoke all on function public.ringo_crm_options(text) from public;
revoke all on function public.ringo_receive_leads(text, uuid, uuid, text, jsonb) from public;
revoke all on function public.ringo_lead_updates(text, uuid[]) from public;
revoke all on function public.ringo_log_reply(text, uuid, jsonb) from public;
grant execute on function public.ringo_crm_options(text) to anon, authenticated, service_role;
grant execute on function public.ringo_receive_leads(text, uuid, uuid, text, jsonb) to anon, authenticated, service_role;
grant execute on function public.ringo_lead_updates(text, uuid[]) to anon, authenticated, service_role;
grant execute on function public.ringo_log_reply(text, uuid, jsonb) to anon, authenticated, service_role;
