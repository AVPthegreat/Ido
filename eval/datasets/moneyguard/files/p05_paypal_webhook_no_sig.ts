import { Router, Request, Response } from "express";
import { prisma } from "../prisma";

export const paypalRouter = Router();

paypalRouter.post("/paypal/webhook", async (req: Request, res: Response) => {
  const event = req.body;
  const already = await prisma.webhookEvent.findUnique({ where: { id: event.id } });
  if (already) {
    res.status(200).end();
    return;
  }
  await prisma.webhookEvent.create({ data: { id: event.id } });
  if (event.event_type === "PAYMENT.CAPTURE.COMPLETED") {
    await prisma.order.update({
      where: { paypalOrderId: event.resource.supplementary_data.related_ids.order_id },
      data: { status: "PAID" },
    });
  }
  res.status(200).end();
});
