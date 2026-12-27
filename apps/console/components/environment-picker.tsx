import type { ReactNode } from "react";
import type { Environment } from "@/lib/types";

/** Switches the page to another environment. `children` carries what else the page must keep. */
export function EnvironmentPicker({
  environments,
  selected,
  children,
}: {
  environments: Environment[];
  selected: Environment | undefined;
  children?: ReactNode;
}) {
  return (
    <form className="environment-picker" method="get">
      {children}
      <label htmlFor="environment">Environment</label>
      <select id="environment" name="environment" defaultValue={selected?.id}>
        {environments.map((item) => (
          <option key={item.id} value={item.id}>
            {item.name} · {item.type.replaceAll("_", " ")}
          </option>
        ))}
      </select>
      <button className="button button-secondary" type="submit">
        Apply scope
      </button>
    </form>
  );
}
