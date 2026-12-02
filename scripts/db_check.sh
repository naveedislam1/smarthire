#!/usr/bin/env bash
# Row counts and samples straight from each service's database (Postgres +
# MongoDB), to confirm what the APIs/events actually persisted.
#   ./scripts/db_check.sh [compose-project]   (default: smarthire)
set -uo pipefail
P=${1:-smarthire}
q() { # service db sql
  echo "--- $2: $3"
  docker compose -p "$P" exec -T "$1" psql -U smarthire -d "$2" -At -F ' | ' -c "$3" 2>&1
}
q auth-db auth "select role, count(*) from users group by role order by 1"
q candidates-db candidates "select (select count(*) from candidates) candidates, (select count(*) from candidate_profiles) profiles, (select count(*) from candidate_resumes) resumes"
q jobs-db jobs "select status, count(*) from jobs group by status order by 1"
q jobs-db jobs "select title, location, employment_type, status, jsonb_array_length(extracted_keywords) kw from jobs order by created_at desc limit 6"
q applications-db applications "select status, count(*) from applications group by status order by 1"
q applications-db applications "select (select count(*) from application_notes) notes, (select count(*) from interviews) interviews, (select count(*) from job_refs) job_refs, (select count(*) from candidate_refs) candidate_refs"
q scoring-db scoring "select count(*) scores, round(avg(score)::numeric,2) avg_score, min(score) min, max(score) max from application_scores"
q notifications-db notifications "select email_status, count(*) from notifications group by 1 order by 1"
q analytics-db analytics "select (select count(*) from user_facts) users, (select count(*) from job_facts) jobs, (select count(*) from application_facts) apps, (select count(*) from processed_events) events, (select count(*) from system_error_facts) errors, (select count(*) from assistant_facts) assistant"
q ai-db assistant "select (select count(*) from job_docs) job_docs, (select count(*) from candidate_docs) cand_docs, (select count(*) from score_docs) score_docs, (select count(*) from assistant_interactions) interactions, (select count(*) from assistant_tasks) tasks"
echo "--- outbox backlog (unpublished rows; should be ~0)"
for pair in auth-db:auth candidates-db:candidates jobs-db:jobs applications-db:applications scoring-db:scoring; do
  docker compose -p "$P" exec -T "${pair%%:*}" psql -U smarthire -d "${pair##*:}" -At -c "select '${pair##*:}', count(*) from outbox_events where published = false" 2>&1 | head -1
done
echo "--- mongo: raw event store"
docker compose -p "$P" exec -T mongo mongosh --quiet --eval 'db.getMongo().getDBNames().forEach(n=>{if(!["admin","local","config"].includes(n)){const d=db.getSiblingDB(n);d.getCollectionNames().forEach(c=>print(n+"."+c+": "+d[c].countDocuments()))}})' 2>&1
