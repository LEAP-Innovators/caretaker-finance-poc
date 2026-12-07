-- Shared contract (spec section 4). Money is whole cents, dates are YYYY-MM-DD, times are UTC ISO strings.
-- Each part writes only its own tables; the Summarizer only reads.

create table if not exists caretakers (          -- seed
  id   text primary key,
  name text not null
);

create table if not exists people (              -- seed
  id           text primary key,
  name         text not null,
  caretaker_id text not null references caretakers(id),
  fund_type    text not null
);

create table if not exists balances (            -- Resident funds: what the facility's ledger held on a day (balances.py)
  person_id     text primary key references people(id),
  opening_cents integer not null,
  opening_date  text not null                    -- transactions from this day on are counted against it
);

create table if not exists drafts (              -- Receipts: a read bill waiting for a person's check
  id            text primary key,
  person_id     text not null references people(id),
  photo_key     text,
  body          text not null,                   -- the draft JSON returned by POST /receipts/scan
  saved_bill_id text references bills(id),
  created_at    text not null
);

create table if not exists bills (               -- Receipts
  id           text primary key,
  person_id    text not null references people(id),
  caretaker_id text not null references caretakers(id),
  shop         text not null,
  bill_date    text not null,
  total_cents  integer not null check (total_cents >= 0),
  tax_cents    integer check (tax_cents is null or tax_cents >= 0),
  photo_path   text,
  status       text not null check (status in ('needs_check', 'saved')),
  duplicate_of text references bills(id),
  created_at   text not null
);
create index if not exists bills_person_date on bills(person_id, bill_date);

create table if not exists bill_items (          -- Receipts
  id          text primary key,
  bill_id     text not null references bills(id),
  description text,
  quantity    text,
  total_cents integer,
  category    text not null check (category in ('groceries', 'pharmacy', 'medical', 'personal care', 'household',
                                                'clothing', 'transport', 'utilities', 'other'))
);
create index if not exists bill_items_bill on bill_items(bill_id);

create table if not exists statements (          -- Reconciliation
  id          text primary key,
  person_id   text not null references people(id),
  month       text not null,                      -- YYYY-MM
  file_name   text,
  imported_at text not null
);

create table if not exists card_lines (          -- Reconciliation
  id           text primary key,
  statement_id text not null references statements(id),
  person_id    text not null references people(id),
  line_date    text not null,
  description  text not null,
  amount_cents integer not null                   -- money out is negative, as in the statement file
);

create table if not exists item_vectors (        -- Summarizer: each receipt item as a vector, for search by meaning
  item_id text primary key references bill_items(id),
  said    text not null,                         -- the words that were embedded; embedded again when they change
  vector  blob not null                          -- 32-bit floats, unit length (summarizer/search.py)
);

create table if not exists matches (             -- Reconciliation
  id           text primary key,
  bill_id      text not null references bills(id),
  card_line_id text not null unique references card_lines(id),   -- a card line is never matched twice
  method       text not null check (method in ('auto', 'person')),
  matched_at   text not null
);

create table if not exists flags (               -- Reconciliation; Receipts writes duplicate_bill and unclear_bill
  id           text primary key,
  kind         text not null check (kind in ('duplicate_bill', 'missing_receipt', 'amount_mismatch', 'unusual_amount',
                                             'choose_match', 'unclear_bill')),
  bill_id      text references bills(id),
  card_line_id text references card_lines(id),
  detail       text not null,
  status       text not null default 'open' check (status in ('open', 'closed')),
  created_at   text not null
);

create table if not exists conversations (       -- Summarizer: one thread of questions
  id         text primary key,
  caller_id  text not null,
  person_id  text references people(id),
  title      text not null,                       -- first question
  created_at text not null,
  updated_at text not null
);

create table if not exists chats (               -- Summarizer: one question/answer in a conversation
  id               text primary key,
  conversation_id  text not null references conversations(id),
  question         text not null,
  answer           text not null,
  bill_ids         text not null default '[]',    -- JSON list
  figures          text not null default '[]',    -- JSON list of cents (for follow-up guards)
  steps            text not null default '[]',    -- JSON list of plain "how I worked this out" lines
  tools_used       text not null default '[]',    -- JSON list
  visual           text not null default 'null',  -- JSON: the picture beside the answer (summarizer/visual.py)
  context          text not null default '',      -- a saved scan, statement or list: what it showed, for follow-ups
  created_at       text not null
);

create table if not exists feedback (            -- a thumbs up or down on an answer, with who gave it (app/feedback.py)
  id          text primary key,
  chat_id     text not null references chats(id),
  caller_id   text not null,                     -- who gave it
  person_id   text references people(id),        -- the resident the answer was about
  rating      text not null check (rating in ('up', 'down')),
  reasons     text not null default '[]',        -- JSON list: why, picked from feedback.REASONS for that rating
  note        text not null default '',          -- optional: what was wrong or right
  created_at  text not null,
  updated_at  text not null,
  unique (chat_id, caller_id)                    -- one rating per person per answer; a second one replaces it
);

create table if not exists pending_work (         -- work that must follow a commit (an outbox), kept until it is done
  id         text primary key,
  kind       text not null,                       -- bill_saved: match the bill to card lines, update the graph
  bill_id    text not null references bills(id),
  person_id  text not null references people(id),
  tries      integer not null default 0,
  last_error text,                                -- the error type of the last try, never its message
  created_at text not null,
  done_at    text
);
create index if not exists pending_work_undone on pending_work (done_at, created_at);

create table if not exists spike_reviews (        -- Anomaly Detector: a spending spike a person checked
  person_id   text not null references people(id),
  month       text not null,
  category    text not null,
  reviewer    text not null,
  reviewed_at text not null,
  primary key (person_id, month, category)
);

create table if not exists flag_reviews (
  flag_id text primary key references flags(id),
  reviewer text not null,
  reviewed_at text not null
);

-- Looked up on every page load: the workspace, free bills, open flags and recent chats.
create index if not exists flags_card_line on flags(card_line_id);
create index if not exists flags_bill on flags(bill_id);
create index if not exists matches_bill on matches(bill_id);
create index if not exists card_lines_person_date on card_lines(person_id, line_date);
create index if not exists chats_conversation on chats(conversation_id, created_at);
create index if not exists conversations_caller_person on conversations(caller_id, person_id, updated_at);
