-- ClipMaster Studio usage analytics setup
create table if not exists public.clipmaster_presence (
  user_id uuid primary key references auth.users(id) on delete cascade,
  last_seen timestamptz not null default now()
);
create table if not exists public.clipmaster_daily_visitors (
  visit_date date not null default (now() at time zone 'utc')::date,
  user_id uuid not null references auth.users(id) on delete cascade,
  primary key (visit_date, user_id)
);
alter table public.clipmaster_presence enable row level security;
alter table public.clipmaster_daily_visitors enable row level security;
revoke all on public.clipmaster_presence from anon, authenticated;
revoke all on public.clipmaster_daily_visitors from anon, authenticated;

create or replace function public.clipmaster_track_visit()
returns json language plpgsql security definer set search_path = '' as $$
declare uid uuid := auth.uid();
begin
  if uid is null then raise exception 'Authentication required'; end if;
  insert into public.clipmaster_presence(user_id,last_seen)
  values(uid,now()) on conflict(user_id) do update set last_seen=excluded.last_seen;
  insert into public.clipmaster_daily_visitors(visit_date,user_id)
  values((now() at time zone 'utc')::date,uid) on conflict do nothing;
  return json_build_object('ok',true);
end; $$;

create or replace function public.clipmaster_admin_stats()
returns json language plpgsql security definer set search_path = '' as $$
declare result json;
begin
  if lower(coalesce(auth.jwt()->>'email','')) <> 'insurali2002@gmail.com' then
    raise exception 'Admin access only' using errcode='42501';
  end if;
  select json_build_object(
    'registered_users',(select count(*) from auth.users),
    'total_visitors',(select count(*) from public.clipmaster_presence),
    'today_visitors',(select count(*) from public.clipmaster_daily_visitors where visit_date=(now() at time zone 'utc')::date),
    'active_users',(select count(*) from public.clipmaster_presence where last_seen > now()-interval '5 minutes')
  ) into result;
  return result;
end; $$;
revoke all on function public.clipmaster_track_visit() from public;
revoke all on function public.clipmaster_admin_stats() from public;
grant execute on function public.clipmaster_track_visit() to authenticated;
grant execute on function public.clipmaster_admin_stats() to authenticated;
