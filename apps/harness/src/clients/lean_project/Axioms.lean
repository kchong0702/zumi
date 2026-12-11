import Lean

open Lean Meta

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
    |>.set `pp.maxSteps maxSteps
  let mut declarations := #[]
  for (name, info) in env.constants.map₁.toList do
    if env.getModuleIdxFor? name == some proof then
      let (declaration, _) ← (MetaM.run' do
          let statement ← PrettyPrinter.ppExpr info.type
          let (theorems, declaredInFile) := info.type.getUsedConstants
            |>.filter (env.getModuleIdxFor? · == some proof)
            |>.partition (env.find? · matches some (.thmInfo _))
          let bound ← IO.mkRef ({} : NameSet)
          info.type.forEach fun
            | .forallE name .. | .lam name .. | .letE name .. =>
              bound.modify (·.insert name.eraseMacroScopes)
            | _ => pure ()
          let isTheorem := info matches .thmInfo _ &&
            !(← isAutoDeclOrPrivate_Internal name) && (← isProp info.type)
          return Json.mkObj
            [("name", toJson name), ("theorem", isTheorem),
             ("statement", toJson (statement.pretty width)),
             ("declared_in_file", toJson declaredInFile),
             ("names", toJson (info.levelParams ++ theorems.toList ++
                (← bound.get).toList.filter (!·.isAnonymous))),
             ("axioms", toJson (← collectAxioms name))]
          : CoreM Json).toIO { fileName := "Proof.lean", fileMap := default, options } { env }
      declarations := declarations.push declaration
  IO.println (Json.arr declarations).compress
