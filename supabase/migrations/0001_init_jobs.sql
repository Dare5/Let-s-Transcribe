create table if not exists jobs (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references auth.users(id) on delete cascade,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  status text not null default 'pending'
    check (status in ('pending','extracting','transcribing','translating','done','error')),
  source_type text not null check (source_type in ('youtube','upload')),
  source_url text,
  language text not null check (language in ('zh','ja','ko')),
  video_title text,
  gladia_job_id text,
  audio_storage_path text,
  transcript jsonb,
  pdf_storage_path text,
  error_message text
);

create index if not exists jobs_user_id_created_at_idx
  on jobs (user_id, created_at desc);

alter table jobs enable row level security;

create policy "Users can view their own jobs"
  on jobs for select
  using (auth.uid() = user_id);

create policy "Users can insert their own jobs"
  on jobs for insert
  with check (auth.uid() = user_id);

create policy "Users can update their own jobs"
  on jobs for update
  using (auth.uid() = user_id);
