-- Supabase setup/update for the dorm AC balance app.
-- Run this in Supabase Dashboard -> SQL Editor.
-- Your existing REST table endpoint is /rest/v1/ac_balance.

create table if not exists public.ac_balance (
  id bigserial primary key,
  room_id text not null,
  sex text not null,
  ts bigint not null,
  balance numeric not null,
  raw_text text not null,
  created_at timestamptz not null default now(),
  unique (room_id, sex, ts)
);

create index if not exists ac_balance_room_ts_idx
  on public.ac_balance (room_id, sex, ts desc);

alter table public.ac_balance enable row level security;

-- If the app uses a service_role key stored server-side, these anon policies are not needed.
-- The key Pearl gave is publishable/anon, so INSERT is currently blocked by RLS unless
-- the policy below is enabled. This policy is intentionally restricted to B108/Female.

drop policy if exists "anon read B108 female AC samples" on public.ac_balance;
create policy "anon read B108 female AC samples"
  on public.ac_balance
  for select
  to anon
  using (room_id = 'B108' and sex = '0');

drop policy if exists "anon insert B108 female AC samples" on public.ac_balance;
create policy "anon insert B108 female AC samples"
  on public.ac_balance
  for insert
  to anon
  with check (room_id = 'B108' and sex = '0');
