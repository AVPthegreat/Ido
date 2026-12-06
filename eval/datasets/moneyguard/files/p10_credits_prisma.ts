import { prisma } from "./prisma";

export async function spendCredits(userId: string, cost: number): Promise<number> {
  const user = await prisma.user.findUniqueOrThrow({ where: { id: userId } });
  if (user.credits < cost) {
    throw new Error("not enough credits");
  }
  user.credits = user.credits - cost;
  await prisma.user.update({ where: { id: userId }, data: { credits: user.credits } });
  return user.credits;
}
