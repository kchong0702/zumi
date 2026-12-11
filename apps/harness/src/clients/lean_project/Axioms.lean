import Lean

open Lean Meta

partial def renamed (maxSteps : Nat) (e : Expr) : StateT (Nat × Nat) Option Expr := do
  let (binders, steps) ← get
  if steps == maxSteps then failure
  set (binders, steps + 1)
  let fresh : StateT (Nat × Nat) Option Name :=
    modifyGet fun (binders, steps) => (.mkSimple s!"x_{binders + 1}", (binders + 1, steps))
  match e with
  | .forallE _ type body info =>
    return .forallE (← fresh) (← renamed maxSteps type) (← renamed maxSteps body) info
  | .lam _ type body info =>
    return .lam (← fresh) (← renamed maxSteps type) (← renamed maxSteps body) info
  | .letE _ type value body nondep =>
    return .letE (← fresh) (← renamed maxSteps type) (← renamed maxSteps value)
      (← renamed maxSteps body) nondep
  | .app function argument =>
    return .app (← renamed maxSteps function) (← renamed maxSteps argument)
  | .proj typeName index value => return .proj typeName index (← renamed maxSteps value)
  | .mdata _ value => renamed maxSteps value
  | e => return e

def main (args : List String) : IO Unit := do
  let some [maxSteps, width] := args.mapM String.toNat?
    | throw <| IO.userError "Axioms.lean takes the most steps to print a statement in and the width to print it at"
  initSearchPath (← findSysroot)
  let env ← importModules #[{ module := `Proof }] {}
  let some proof := env.getModuleIdx? `Proof
    | throw <| IO.userError "Proof is not built"
  let options := Options.empty
    |>.setBool `pp.explicit true |>.setBool `pp.fieldNotation false
    |>.setBool `pp.deepTerms true |>.setBool `pp.proofs true
    |>.setBool `pp.universes true
    |>.set `pp.maxSteps maxSteps
  let mut declarations := #[]
  for (name, info) in env.constants.map₁.toList do
    if env.getModuleIdxFor? name == some proof then
      let (declaration, _) ← (MetaM.run' do
          let type := info.type.instantiateLevelParams info.levelParams
            (info.levelParams.mapIdx fun index _ => .param (.mkSimple s!"u_{index + 1}"))
          let statement ← match (renamed maxSteps type).run' (0, 0) with
            | some type => pure ((← PrettyPrinter.ppExpr type).pretty width)
            | none => pure "⋯"
          let (theorems, declaredInFile) := info.type.getUsedConstants
            |>.filter (env.getModuleIdxFor? · == some proof)
            |>.partition (env.find? · matches some (.thmInfo _))
          let isTheorem := info matches .thmInfo _ &&
            !(← isAutoDeclOrPrivate_Internal name) && (← isProp info.type)
          return Json.mkObj
            [("name", toJson name), ("theorem", isTheorem),
             ("statement", toJson statement),
             ("declared_in_file", toJson declaredInFile),
             ("theorems_in_file", toJson theorems),
             ("uses_lean", toJson (info.type.getUsedConstants.any (·.getRoot == `Lean))),
             ("uses_string", toJson (info.type.find? (· matches .lit (.strVal _))).isSome),
             ("axioms", toJson (← collectAxioms name))]
          : CoreM Json).toIO { fileName := "Proof.lean", fileMap := default, options } { env }
      declarations := declarations.push declaration
  IO.println (Json.arr declarations).compress
