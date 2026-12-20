---
name: prove-maths
description: Prove a maths claim in Lean. Read this when an answer rests on a mathematical statement, such as an identity, an inequality or a fact about numbers, that a proof would settle.
metadata:
  author: "kchong0702"
  version: "1.0"
  include_tools: check_lean_proof
---

# Prove maths

Use Lean only for maths claims: statements about numbers, sets, functions and other mathematical objects. Never use it for a claim about the world, such as what a paper found or how a product works.

## Writing the proof

`check_lean_proof` takes a whole Lean 4 file and checks it with Mathlib. Start the file with `import Mathlib`, not with module, then state the claim as a theorem with a name, using Mathlib's definitions, then prove it.

Name the theorem so the check lists it:

- Give it a plain name of ASCII letters, digits, _ and ' only, with the name and each namespace starting with a letter, such as two_add_two or MyClaims.two_add_two. No part may be x_ or u_ followed by digits only, such as x_1 or u_2, the names the check gives variables and universes. Never use a name in « », even though Lean takes one.
- Make it a theorem that is not private. An example is not a theorem.
- Put it at the top level or in a namespace of your own that names nothing the file or Mathlib declares, with no part of its name starting with _, proof_, match_, unsafe_ or grind_. The check leaves out the theorems Lean makes itself, such as a structure's mk.injEq, and any with a name Lean keeps for those, such as foo.eq_1 or foo.eq_def for a def foo, or Nat.casesOn.

Use no private theorem in a statement. Name its variables and universes as you like, such as ε or α.

## What the check passes

It passes the file only when all of these hold:

- lake build succeeds,
- Lean's kernel accepts the file when leanchecker checks it again, so a file that switches off the kernel's check fails,
- Lean reports no sorry, and admit counts as a sorry,
- no listed theorem's statement uses something the file itself declares, such as a def or structure of your own. So state the claim, and every helper theorem, with Mathlib's definitions only. A def or structure of your own may still be used inside a proof, and a statement may hold a proof, such as by omega in ⟨5, by omega⟩ : Fin 10,
- no listed theorem's statement holds a string, such as "x", since a string's text could read as part of the statement,
- no listed theorem's statement uses anything in the Lean namespace, Lean's own metaprogramming types such as Lean.Name or Lean.Expr, which no maths claim needs. Ordinary maths, such as Real.sqrt, Finset.sum, Nat.Prime or Fin 10, uses none,
- nothing the file declares depends on an axiom beyond Lean's standard three, propext, Classical.choice and Quot.sound, as #print axioms lists them. So declare no axiom of your own, and don't use native_decide, which depends on another one,
- every name and statement in the file has only characters that can be printed, and Lean prints every statement in full, with no part left out as ⋯,
- every listed theorem has a plain name, and its statement uses no theorem of the file that is private or not plainly named, though one Lean makes for a proof inside it, such as fin_five._proof_1, is fine,
- the file declares at least one theorem, and the theorems it lists are short enough to list in full.

When it fails, it says why and gives Lean's output. Fix the proof from Lean's errors and check again. After a few failed tries, say the claim is unproven. Never say it is false because the proof failed.

## What a pass means

A pass lists each theorem Lean proved, with its statement as Lean prints it in full with every argument shown, instances and universe levels included. So 2 + 2 = 4 over the naturals reads @Eq.{1} Nat (@HAdd.hAdd.{0, 0, 0} Nat Nat Nat (@instHAdd.{0} Nat instAddNat) (@OfNat.ofNat.{0} Nat (nat_lit 2) (instOfNatNat (nat_lit 2))) (@OfNat.ofNat.{0} Nat (nat_lit 2) (instOfNatNat (nat_lit 2)))) (@OfNat.ofNat.{0} Nat (nat_lit 4) (instOfNatNat (nat_lit 4))). Read the instances and universe levels too: an unusual one can make a statement mean something other than it seems. Lean's notation is off, so a structure is built by its constructor's name, such as Real.ofCauchy, and every binder shows its type. Whatever the file named them, the statement's variables are listed as x_1, x_2 and so on, in the order it binds them, and its universes as u_1, u_2 and so on. So ∀ ε > 0, ∃ δ > 0, δ < ε over the reals reads ∀ (x_1 : Real) (x_2 : @GT.gt.{0} Real Real.instLT x_1 …), @Exists.{1} Real fun (x_3 : Real) => ….

A pass does not mean the theorems say what the claim says. Before you call a claim proved, check that a listed statement says exactly the claim: the same objects, the same hypotheses and the same conclusion, with nothing weakened or added. When they differ, say what the theorem proves instead.

When you use a proved claim in your answer, give the theorem's statement in ordinary notation, meaning exactly what the pass lists, and say it was checked in Lean. That is its source, in place of a page.

## Without the tool

`check_lean_proof` is missing when this run has no Lean sandbox. Then say the claim was not checked in Lean.
