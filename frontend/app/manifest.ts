import type { MetadataRoute } from "next";

export default function manifest(): MetadataRoute.Manifest {
  return {
    name: "Full Nancy",
    short_name: "Nancy",
    description: "Paper-first adaptive trading command center.",
    start_url: "/",
    display: "standalone",
    background_color: "#f6f7f4",
    theme_color: "#111816",
    icons: [
      {
        src: "/icon.svg",
        sizes: "any",
        type: "image/svg+xml"
      }
    ]
  };
}
