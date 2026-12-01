import { notFound, redirect } from "next/navigation";
import { api } from "@/lib/api";
import { Notice, PageHeader, card } from "@/app/components/ui";

export default async function PublishedPage({ params }: { params: Promise<{ slug: string }> }) {
  const { slug } = await params;
  if (!/^[a-f0-9]{32}$/.test(slug)) notFound();
  const result = await api(`/v1/descript/published_projects/${slug}`).catch(() => null);
  if (result?.status === 401) redirect("/login");
  if (result?.status === 404) notFound();
  if (!result?.ok) return <Notice>Studio could not open this publication.</Notice>;
  const page = await result.json();
  const token = new URL(page.download_url).pathname.split("/").at(-1);
  const src = `/published/${slug}/media?ticket=${encodeURIComponent(token ?? "")}`;
  return (
    <article className="mx-auto w-full max-w-4xl space-y-5">
      <PageHeader title={page.metadata.title} />
      <div className={`${card} space-y-4 p-4 sm:p-6`}>
        {page.publish_type === "video"
          ? <video controls preload="metadata" className="w-full rounded-lg" src={src} aria-label={page.metadata.title}>
              <track kind="captions" src={`${src}&captions=1`} label="Captions" />
            </video>
          : <audio controls preload="metadata" className="w-full" src={src} aria-label={page.metadata.title} />}
        <p className="text-sm text-muted">Private · {page.metadata.duration_formatted}</p>
      </div>
    </article>
  );
}
