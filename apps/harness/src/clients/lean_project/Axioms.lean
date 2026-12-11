import Lean

open Lean Meta

def main : IO Unit := do
  initSearchPath (← findSysroot)
  let env ← importModules #[{ module := `Proof }] {}
  let some proof := env.getModuleIdx? `Proof
    | throw <| IO.userError "Proof is not built"
  let options := (Options.empty.setBool `pp.explicit true).setBool `pp.fieldNotation false
  let mut declarations := #[]
  for (name, info) in env.constants.map₁.toList do
    if env.getModuleIdxFor? name == some proof then
      let (declaration, _) ← (do
          let statement ← MetaM.run' (ppExpr info.type)
          let declaredInFile := info.type.getUsedConstants.filter
            (env.getModuleIdxFor? · == some proof)
          return Json.mkObj
            [("name", toJson name), ("theorem", info matches .thmInfo _ && !name.isInternal),
             ("statement", toJson (statement.pretty 1000000)),
             ("declared_in_file", toJson declaredInFile),
             ("axioms", toJson (← collectAxioms name))]
          : CoreM Json).toIO { fileName := "Proof.lean", fileMap := default, options } { env }
      declarations := declarations.push declaration
  IO.println (Json.arr declarations).compress
