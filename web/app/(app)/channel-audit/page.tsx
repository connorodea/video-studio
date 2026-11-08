import { ChannelAuditPreview } from "../../components/ChannelAuditPreview";
import { PageHeader } from "../../components/ui";

export const metadata = { title: "Video review" };

export default function ChannelAuditPage() {
  return <div className="space-y-6"><PageHeader title="Video review" description="Review details you provide." /><ChannelAuditPreview /></div>;
}
