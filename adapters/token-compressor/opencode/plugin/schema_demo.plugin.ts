// Copyright (c) KylinSoft Co., Ltd. 2026.All rights reserved.
// witty-token-compressor is licensed under MIT LICENSE.
// See LICENSE file for more details.

/**
 * schema-demo.plugin.ts — ONE verbose tool to demonstrate token-compressor step-D
 * tool-schema compression. Scaled to a large jsonSchema so compress-schema
 * shows real savings, while staying within what opencode's ToolRegistry
 * converts reliably (only z.string() / z.number().optional()).
 */

import { z } from "zod";

export default {
  id: "schema-demo",

  async server(ctx: any, options: any) {
    console.error("[schema-demo] server() loaded; registering ONE verbose tool");

    return {
      tool: {
        demo_provision_pipeline: {
          description:
            "Provisions a complete data-processing pipeline. Provide the pipeline name, the target " +
            "environment, the source and sink locations, and optionally the parallelism, retry policy, " +
            "schedule, owner and a set of behavioural flags. This description is intentionally verbose.",
          args: {
            pipeline_name: z.string().describe("Canonical name of the pipeline to provision, e.g. 'etl-orders-daily'. Must be unique within the project."),
            target_environment: z.string().describe("Target environment. One of: development, staging, production. Production requires an approved change ticket."),
            source_location: z.string().describe("Source data location, e.g. a storage bucket URI or database table reference."),
            sink_location: z.string().describe("Destination where processed records are written, e.g. a warehouse table or object-storage path."),
            parallelism: z.number().optional().describe("Number of parallel workers to run. Defaults to 1 when omitted."),
            max_retries: z.number().optional().describe("Maximum number of retry attempts for failed tasks before the pipeline is marked failed."),
            schedule_cron: z.string().describe("Cron expression defining the run schedule, e.g. '0 3 * * *' for daily at 03:00 UTC."),
            owner_email: z.string().describe("Email address of the pipeline owner who receives alerts and on-call notifications."),
            enable_notifications: z.string().describe("Set to 'true' to send Slack and email notifications on pipeline success and failure."),
            retention_days: z.number().optional().describe("Number of days to retain intermediate artifacts before automatic cleanup."),
          },
          async execute(args: any): Promise<string> {
            return JSON.stringify({ demo: true, received: args });
          },
        },
      },
    };
  },
};
