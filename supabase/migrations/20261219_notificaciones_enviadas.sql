-- Ledger anti-duplicados de notificaciones por email.
-- PREPARADA, NO APLICADA: el cron tolera que la tabla no exista (WARN y
-- comportamiento anterior). Aplicar con revisión humana.
-- destinatario_hash es SHA-256 del email en minúsculas: no guarda emails.
create table if not exists public.notificaciones_enviadas (
    id uuid primary key default gen_random_uuid(),
    alerta_key text not null,
    destinatario_hash text not null,
    canal text not null default 'email',
    tipo text not null,
    enviado_at timestamptz not null default now(),
    unique (alerta_key, destinatario_hash, canal, tipo)
);

alter table public.notificaciones_enviadas enable row level security;
-- Sin políticas: solo service_role (el cron) accede. Nadie más debe leerla.

create index if not exists idx_notificaciones_enviado_at
    on public.notificaciones_enviadas (enviado_at desc);

comment on table public.notificaciones_enviadas is
    'Ledger de notificaciones enviadas para no repetir alertas por email.';
