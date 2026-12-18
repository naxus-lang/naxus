var builder = WebApplication.CreateBuilder(args);
builder.Logging.ClearProviders();
var app = builder.Build();
app.Run(async ctx => {
    if (ctx.Request.Path == "/api/wait") await Task.Delay(10);
    ctx.Response.ContentType = "text/plain";
    ctx.Response.ContentLength = 2;
    await ctx.Response.WriteAsync("ok");
});
app.Run("http://127.0.0.1:19084");
