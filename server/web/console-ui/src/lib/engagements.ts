import type { Finding } from "@/engine/shared";

export interface EngagementRecord {
  id: string; name: string; description: string; notes?: string;
  scanIds: string[]; createdAt: string; updatedAt: string; revision: number;
  createdBy?: { userId: string; displayName: string };
  updatedBy?: { userId: string; displayName: string };
}
