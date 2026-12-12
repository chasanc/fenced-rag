"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { NavigationMenu, NavigationMenuItem, NavigationMenuLink, NavigationMenuList } from "@/components/ui/navigation-menu";

const ITEMS = [
  { href: "/", label: "Chat" },
  { href: "/documents", label: "Documents" },
  { href: "/login", label: "Admin" }, // /login until step 5b adds the admin page
];

export function TopMenu() {
  const path = usePathname();
  return (
    <header className="flex items-center gap-4 border-b px-4 py-2">
      <span className="font-semibold">fenced-rag</span>
      <NavigationMenu aria-label="Main">
        <NavigationMenuList>
          {ITEMS.map(({ href, label }) => (
            <NavigationMenuItem key={href}>
              <NavigationMenuLink
                render={<Link href={href} />}
                active={path === href}
                aria-current={path === href ? "page" : undefined}
              >
                {label}
              </NavigationMenuLink>
            </NavigationMenuItem>
          ))}
        </NavigationMenuList>
      </NavigationMenu>
    </header>
  );
}
