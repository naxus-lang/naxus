require("reflect-metadata");
const {Controller, Get, Module} = require("@nestjs/common");
const {NestFactory} = require("@nestjs/core");
const {Pool} = require("pg");

async function main() {
  const config = {host: process.env.PGHOST, user: "postgres", database: "postgres", max: 2};
  if (!config.host?.startsWith("/")) throw Error("Private socket required");
  let read;
  if (process.argv[2] === "prisma") {
    const {PrismaClient} = require("@prisma/client");
    const {PrismaPg} = require("@prisma/adapter-pg");
    const db = new PrismaClient({adapter: new PrismaPg(config)});
    read = async () => (await db.$queryRaw`SELECT 1 AS value`)[0].value;
  } else {
    const {drizzle} = require("drizzle-orm/node-postgres");
    const {sql} = require("drizzle-orm");
    const db = drizzle(new Pool(config));
    read = async () => (await db.execute(sql`SELECT 1 AS value`)).rows[0].value;
  }
  class Probe {
    async probe() {
      if (await read() !== 1) throw Error("bad value");
      return "ok";
    }
  }
  Controller("db")(Probe);
  Get("probe")(Probe.prototype, "probe", Object.getOwnPropertyDescriptor(Probe.prototype, "probe"));
  class App {}
  Module({controllers:[Probe]})(App);
  const app = await NestFactory.create(App, {logger:false});
  await app.listen(19085,"127.0.0.1");
}
main().catch(e => { console.error(e); process.exit(1); });
