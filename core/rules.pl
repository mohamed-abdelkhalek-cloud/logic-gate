%% rules.pl -- generic logic-gate checker. Reused unchanged across tasks.
%% Inputs: verify/spec.pl (human-approved data) + verify/facts.pl (extracted).
%% See docs/guide.md for a walkthrough of every predicate.

:- discontiguous violation/1.

%% ---------- Acceptance criteria ----------
violation(criterion_untested(C)) :-
    criterion(C, test, _),
    \+ ( test(T, C), test_result(T, passed) ).

violation(test_failed(T)) :-
    test_result(T, failed).

violation(tests_not_rerun(F)) :-             % results predate this file's content
    changed_since_tests(F).

violation(orphan_test(T)) :-                 % test not linked to any criterion
    test_result(T, _),
    \+ test(T, _).

violation(unknown_criterion(T, C)) :-        % test tagged with an id not in the spec
    test(T, C),
    \+ criterion(C, _, _).

violation(policy_broken(C, P)) :-
    criterion(C, policy(P), _),
    \+ policy_holds(P).

policy_holds(protected_unchanged) :-
    \+ ( protected_path(F), changed_file(F) ).
policy_holds(constants_match) :-
    forall(expected_const(M, N, V), const(M, N, V)).

%% ---------- Scope & architecture ----------
allowed(F) :- allowed_change(F).
allowed(F) :- allowed_prefix(P), sub_atom(F, 0, _, _, P).

violation(out_of_scope_change(F)) :-
    changed_file(F),
    \+ allowed(F).

violation(forbidden_import(A, B)) :-
    forbidden_import(A, B),
    imports(A, B).

%% ---------- TDD process, checked against the agent's tool-call trace ----------
code_file(F) :- source_dir(D), sub_atom(F, 0, _, _, D), \+ test_file(F).  % tests may sit inside a package
test_file(F) :- test_dir(D),   sub_atom(F, 0, _, _, D).

first_code_edit(N) :-
    aggregate_all(min(M), ( step(M, edit, F), code_file(F) ), N).

violation(code_before_test) :-               % tests must be written first
    first_code_edit(Nc),
    \+ ( step(Nt, edit, T), test_file(T), Nt < Nc ).

%% A test run counts as the agent's own evidence only when run_by(N, agent).
%% Runs by the user (lg) or an unknown actor can verify the code, not the process.
agent_run(N, R) :- step(N, run_tests, R), run_by(N, agent).

violation(no_red_phase) :-                   % the agent saw the tests fail before code
    first_code_edit(Nc),
    \+ ( agent_run(Nr, fail), Nr < Nc ).

violation(no_agent_green) :-                 % the agent saw the tests pass after code
    first_code_edit(Nc),
    \+ ( agent_run(Ng, pass), Ng > Nc ).

violation(edit_after_last_green(N, F)) :-    % every edit is followed by green (any actor)
    step(N, edit, F),
    \+ ( step(M, run_tests, pass), M > N ).

%% ---------- Report ----------
status(C, test, S) :-
    findall(T, ( test(T, C), test_result(T, passed) ), Ts),
    ( Ts == [] -> S = 'UNCOVERED' ; S = covered_by(Ts) ).
status(_, policy(P), S) :-
    ( policy_holds(P) -> S = holds(P) ; S = 'BROKEN'(P) ).

main :-
    format("== Traceability (prompt -> spec -> evidence) ==~n"),
    forall(criterion(C, K, D),
           ( status(C, K, S), format("~w  ~w~n     ~w~n", [C, S, D]) )),
    findall(V, violation(V), Vs0),
    sort(Vs0, Vs),
    (   Vs == []
    ->  format("~nRESULT: PASS~n")
    ;   length(Vs, L),
        format("~n== Violations ==~n"),
        forall(member(V, Vs), format("  ~q~n", [V])),
        format("~nRESULT: FAIL (~d violations)~n", [L]),
        halt(1)
    ).
