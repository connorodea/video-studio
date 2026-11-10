import { getCatalogTypes, getTemplates } from "@/lib/server";
import { HomeHero } from "../components/HomeHero";

export const dynamic = "force-dynamic";

export default async function HomePage() {
  const templates = await getTemplates();
  const realIds = templates.length > 0 ? templates.map((t) => t.id) : undefined;
  const initialTypes = await getCatalogTypes(realIds);

  return <HomeHero initialTypes={initialTypes} templates={templates} />;
}
