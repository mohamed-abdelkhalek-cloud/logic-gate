%% spec.pl -- THE ONLY FILE A HUMAN REVIEWS BEFORE THE AGENT STARTS.
%% Drafted by the agent from the prompt, approved by a developer,
%% committed at the base revision, and protected from later edits.
%% Facts only: no rules, no variables.
%%
%% Prompt: "Add retry with exponential backoff to fetch_scan().
%%          Max 3 attempts. Never retry on 4xx. Don't touch auth."

:- dynamic criterion/3, expected_const/3, protected_path/1,
           allowed_change/1, allowed_prefix/1, forbidden_import/2,
           source_dir/1, test_dir/1.

%% criterion(Id, HowVerified, Description)
criterion(ac1, test,                        'Retry transient failures (5xx, timeout), max 3 attempts').
criterion(ac2, test,                        'Never retry on 4xx').
criterion(ac3, test,                        'Exponential backoff: 0.5s, 1s, 2s ...').
criterion(ac4, policy(protected_unchanged), 'Auth module and this spec are not modified').
criterion(ac5, policy(constants_match),     'Code constants equal the numbers in the prompt').

%% Numbers from the prompt that must appear literally in code
expected_const('client.fetch', 'MAX_ATTEMPTS', 3).
expected_const('client.fetch', 'BASE_DELAY', 0.5).

%% Repo layout
source_dir('client/').
test_dir('tests/').

%% Scope of the change
protected_path('client/auth.py').
protected_path('verify/spec.pl').
allowed_change('client/fetch.py').
allowed_prefix('tests/').

%% Architecture: auth is a lower layer and must never depend on fetch
forbidden_import('client.auth', 'client.fetch').
