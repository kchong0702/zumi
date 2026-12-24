import * as Select from "@radix-ui/react-select";
import { Check, ChevronDown, type LucideIcon } from "lucide-react";
import styles from "./MenuSelect.module.css";

export interface MenuOption<Value extends string> {
  value: Value;
  icon: LucideIcon;
  name: string;
  description: string;
}

export default function MenuSelect<Value extends string>({
  heading,
  value,
  options,
  side,
  align,
  onChange,
}: {
  heading: string;
  value: Value;
  options: MenuOption<Value>[];
  side: "top" | "bottom";
  align: "start" | "end";
  onChange: (value: Value) => void;
}) {
  const chosen = options.find((option) => option.value === value);
  return (
    <Select.Root value={value} onValueChange={onChange}>
      <Select.Trigger
        className={styles.trigger}
        aria-label={`${heading} ${chosen?.name ?? ""}`}
      >
        {chosen && <chosen.icon size={15} />}
        {chosen?.name}
        <ChevronDown size={13} className={styles.chevron} />
      </Select.Trigger>
      <Select.Portal>
        <Select.Content
          className={styles.menu}
          position="popper"
          side={side}
          align={align}
          sideOffset={8}
          collisionPadding={12}
        >
          <Select.Viewport>
            <Select.Group>
              <Select.Label className={styles.heading}>{heading}</Select.Label>
              {options.map(({ value, icon: Icon, name, description }) => (
                <Select.Item
                  key={value}
                  value={value}
                  className={styles.option}
                >
                  <Icon size={16} className={styles.icon} />
                  <span className={styles.text}>
                    <span className={styles.name}>
                      <Select.ItemText>{name}</Select.ItemText>
                    </span>
                    <span className={styles.description}>{description}</span>
                  </span>
                  <Select.ItemIndicator className={styles.tick}>
                    <Check size={15} />
                  </Select.ItemIndicator>
                </Select.Item>
              ))}
            </Select.Group>
          </Select.Viewport>
        </Select.Content>
      </Select.Portal>
    </Select.Root>
  );
}
