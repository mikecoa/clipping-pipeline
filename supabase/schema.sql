-- Run in the Supabase SQL editor before migrating local metadata.
create table if not exists public.app_records (
  owner_id uuid not null references auth.users(id) on delete cascade,
  collection text not null check (collection in ('clips', 'edits', 'calendar', 'stats', 'accounts', 'links', 'discover')),
  record_key text not null,
  data jsonb not null check (jsonb_typeof(data) = 'object'),
  updated_at timestamptz not null default now(),
  primary key (owner_id, collection, record_key)
);

alter table public.app_records enable row level security;
revoke all on public.app_records from anon;
grant select on public.app_records to authenticated;
grant select, insert, update, delete on public.app_records to service_role;
create policy "Owners read their records" on public.app_records
  for select to authenticated using (owner_id = (select auth.uid()));

-- Only the local PC, holding the service-role key, can replace collections.
-- The companion site uses the authenticated user's JWT and cannot call this RPC.
create or replace function public.replace_app_collection(
  p_owner_id uuid, p_collection text, p_records jsonb
) returns void language plpgsql security definer set search_path = public as $$
begin
  if auth.role() <> 'service_role' then
    raise exception 'Service role required';
  end if;
  if p_collection not in ('clips', 'edits', 'calendar', 'stats', 'accounts', 'links', 'discover')
      or jsonb_typeof(p_records) <> 'object' then
    raise exception 'Invalid collection or records';
  end if;
  delete from public.app_records where owner_id = p_owner_id and collection = p_collection;
  insert into public.app_records (owner_id, collection, record_key, data)
  select p_owner_id, p_collection, key, value from jsonb_each(p_records);
end;
$$;
revoke all on function public.replace_app_collection(uuid, text, jsonb) from public, anon, authenticated;
grant execute on function public.replace_app_collection(uuid, text, jsonb) to service_role;
