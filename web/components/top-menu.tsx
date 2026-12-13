"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { NavigationMenu, NavigationMenuItem, NavigationMenuLink, NavigationMenuList } from "@/components/ui/navigation-menu";

const ITEMS = [
  { href: "/", label: "Chat" },
  { href: "/documents", label: "Documents" },
  { href: "/admin", label: "Admin" }, // the page sends a visitor without a session to /login
];

export function TopMenu() {
  const path = usePathname();
  return (
    <header className="flex items-center gap-4 border-b px-4 py-2">
      <span className="flex items-center gap-2 font-semibold">
        {/* eslint-disable-next-line @next/next/no-img-element -- small static SVG, nothing to optimise */}
        <img src="/logo-mark.svg" alt="" width={26} height={26} />
        fenced-rag
      </span>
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
